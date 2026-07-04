"""Native scenario detector — Prior-RTH Failed Breakout (bull-trap / bear-trap reversal).

Subscribes to PriceUpdatedEvent (LIVE ONLY — prod price feed). Aggregates the tick stream
into 5-minute OHLC bars per ticker and, on each completed bar, re-scans today's session for
the failed-breakout formation against the prior RTH session high/low:

  take-out (sweep/close beyond the level, run-in ≥ min_move from the 05:30 pre-market extreme)
  → held ≥ min_hold bars beyond → RECLAIM (a close back through the level before the split
  time). The advisory fires at the reclaim — the actionable reversal moment.

This is the live port of scripts/analysis/prev_rth_high_low_reclaim_failure.py. The sniff's
"stay-out until hold-end" is a backtest scoring device and is intentionally dropped: live we
fire once per formation at the reclaim.

ADVISORY ONLY: the alert is stored with publish_event=False (never publishes
TradeAlertStoredEvent, never qualifies, never opens a trade), broadcast to the Native Alerts
feed, and announced via TTS + optional push. PRTHFB is never in TRADE_ALERT_SOURCES.

Config is the operator-tweakable PriorRthFailedBreakoutConfig (system_settings; Native Alerts
→ Scenarios). Design: plans/native-alerts-feed-and-scenarios.md.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date, datetime
from typing import Callable, Optional

import asyncpg

from constants.market import TIMEZONE_PT
from events.types import PriceUpdatedEvent
from repositories.levels import LevelRepository
from repositories.system_settings import SystemSettingsRepository
from schemas.alerts import TradeAlertRequest
from schemas.scenarios import PriorRthFailedBreakoutConfig, ScenariosConfig
from services.alerts.trade_alert_service import TradeAlertService
from services.price_fetch_service import PriceFetchService
from services.scenario_settings import load_scenarios_config
from utils.logger import log_error, log_info
from utils.ticker import native_ticker_allowed, normalize_ticker
from utils.time import to_pt

_ICON = "📉"
_SOURCE = "PRTHFB"
_EVENT_ID = "native_alerts.prior_rth_failed_breakout"
_BUCKET_MIN = 5
_RTH_OPEN_MIN = 6 * 60 + 30  # 06:30 PT
_CFG_TTL_S = 30.0


def _minute_of_day_pt(ts: datetime) -> int:
    pt = to_pt(ts)
    return pt.hour * 60 + pt.minute


def _hhmm(minute_of_day: int) -> str:
    return f"{minute_of_day // 60:02d}:{minute_of_day % 60:02d}"


def _parse_min(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


@dataclass
class _Bar:
    open_min: int  # PT minute-of-day of the bar's START
    o: float
    h: float
    l: float
    c: float


@dataclass
class _Formation:
    side: str  # "high" | "low"
    level: float
    poke_extreme: float
    run_pts: float
    take_out_min: int
    reclaim_min: int
    held_bars: int

    @property
    def signature(self) -> tuple[str, int, int]:
        """Identifies one formation so it fires once (a genuinely new take-out later in the
        session has a different take-out/reclaim minute and is a fresh signature)."""
        return (self.side, self.take_out_min, self.reclaim_min)


class _SessionState:
    __slots__ = (
        "session_date",
        "bars",
        "cur_bucket",
        "cur",
        "seeded",
        "prev_high",
        "prev_low",
        "levels_at",
        "fired",
        "last_fire",
    )

    def __init__(self, session_date: date) -> None:
        self.session_date = session_date
        self.bars: list[_Bar] = []
        self.cur_bucket: Optional[int] = None
        self.cur: Optional[_Bar] = None
        self.seeded: bool = False
        self.prev_high: Optional[float] = None
        self.prev_low: Optional[float] = None
        self.levels_at: float = 0.0
        self.fired: set[tuple[str, int, int]] = set()
        self.last_fire: float = 0.0


def _min_move_for(cfg: PriorRthFailedBreakoutConfig, ticker: str) -> float:
    return cfg.min_move_mnq_pts if ticker == "MNQ" else cfg.min_move_mes_pts


def _bucket_of(minute_of_day: int) -> int:
    return (minute_of_day // _BUCKET_MIN) * _BUCKET_MIN


def _aggregate_completed_bars(
    ticks: list[tuple[datetime, float]], exclude_bucket: Optional[int]
) -> list[_Bar]:
    """Fold (ts, price) ticks into completed 5m OHLC bars keyed by PT bucket-start minute.
    The in-progress bucket (`exclude_bucket`) is dropped so the developing bar isn't scanned."""
    by_bucket: dict[int, _Bar] = {}
    for ts, price in ticks:
        b = _bucket_of(_minute_of_day_pt(ts))
        if b == exclude_bucket:
            continue
        bar = by_bucket.get(b)
        if bar is None:
            by_bucket[b] = _Bar(b, price, price, price, price)
        else:
            bar.h = max(bar.h, price)
            bar.l = min(bar.l, price)
            bar.c = price
    return [by_bucket[k] for k in sorted(by_bucket)]


def _detect_side(
    bars: list[_Bar],
    level: float,
    is_high: bool,
    cfg: PriorRthFailedBreakoutConfig,
    split_min: int,
    run_start_min: int,
    min_move: float,
) -> Optional[_Formation]:
    """Port of scan_session's per-side `check`, minus the post-split stay-out. Finds a
    take-out → held ≥ min_hold → reclaim entirely before `split_min`. Fires at the reclaim."""
    rth = [b for b in bars if _RTH_OPEN_MIN <= b.open_min < split_min]
    if len(rth) < 2:
        return None
    pre = [b for b in bars if run_start_min <= b.open_min < _RTH_OPEN_MIN]
    buf = cfg.break_buffer_pts

    def beyond(b: _Bar) -> bool:
        if cfg.takeout_mode == "wick":
            return (b.h > level + buf) if is_high else (b.l < level - buf)
        return (b.c > level + buf) if is_high else (b.c < level - buf)

    idx = [i for i, b in enumerate(rth) if beyond(b)]
    if len(idx) < cfg.min_hold_bars:
        return None
    first_beyond, last_beyond = idx[0], idx[-1]
    loss_i = last_beyond + 1
    if loss_i >= len(rth):  # never reclaimed inside the level before the split
        return None

    poke = rth[first_beyond : loss_i + 1]
    poke_extreme = max(b.h for b in poke) if is_high else min(b.l for b in poke)
    if is_high:
        base = min(b.l for b in rth[: first_beyond + 1])
        pre_ext = min((b.l for b in pre), default=base)
        run = poke_extreme - min(base, pre_ext)
    else:
        base = max(b.h for b in rth[: first_beyond + 1])
        pre_ext = max((b.h for b in pre), default=base)
        run = max(base, pre_ext) - poke_extreme
    if run < min_move:
        return None

    return _Formation(
        side="high" if is_high else "low",
        level=level,
        poke_extreme=poke_extreme,
        run_pts=run,
        take_out_min=rth[first_beyond].open_min,
        reclaim_min=rth[loss_i].open_min,
        held_bars=len(idx),
    )


class ScenarioDetectorSubscriber:
    """Price-stream detector that fires the Prior-RTH Failed Breakout advisory."""

    def __init__(self, get_db_pool: Callable[[], Optional[asyncpg.Pool]]) -> None:
        self.get_db_pool = get_db_pool
        self._state: dict[str, _SessionState] = {}
        self._cfg: Optional[ScenariosConfig] = None
        self._cfg_loaded_at: float = 0.0

    async def _refresh_cfg(self, pool: asyncpg.Pool) -> Optional[ScenariosConfig]:
        now = time.monotonic()
        if self._cfg is not None and (now - self._cfg_loaded_at) < _CFG_TTL_S:
            return self._cfg
        try:
            self._cfg = await load_scenarios_config(SystemSettingsRepository(pool))
        except Exception as e:  # noqa: BLE001 — config errors must not break the price stream
            log_error(f"Scenario: config load failed: {e}")
            return self._cfg
        self._cfg_loaded_at = now
        return self._cfg

    async def handle(self, event: PriceUpdatedEvent) -> None:
        # Live only — the failed-breakout scan needs the real intraday price + levels feed;
        # PRTHFB is advisory (never affects trades) so backtests skip it entirely.
        if event.time_context is not None or event.backtest_run_id is not None:
            return
        pool = self.get_db_pool()
        if pool is None:
            return
        ticker = normalize_ticker(event.ticker)
        try:
            cfg_all = await self._refresh_cfg(pool)
            if cfg_all is None:
                return
            cfg = cfg_all.prior_rth_failed_breakout
            if not native_ticker_allowed(cfg.ticker, ticker):
                return
            await self._on_tick(pool, ticker, cfg, event)
        except Exception as e:  # noqa: BLE001 — detection must never break the price stream
            log_error(f"Scenario PRTHFB handle failed: {e}")

    async def _on_tick(
        self,
        pool: asyncpg.Pool,
        ticker: str,
        cfg: PriorRthFailedBreakoutConfig,
        event: PriceUpdatedEvent,
    ) -> None:
        pt = to_pt(event.timestamp)
        session_date = pt.date()
        st = self._state.get(ticker)
        if st is None or st.session_date != session_date:
            st = _SessionState(session_date)
            self._state[ticker] = st

        if not st.seeded:
            await self._seed(pool, ticker, st, event)

        bucket = _bucket_of(pt.hour * 60 + pt.minute)
        price = event.price

        if st.cur_bucket is None:
            st.cur_bucket = bucket
            st.cur = _Bar(bucket, price, price, price, price)
            return

        if bucket != st.cur_bucket:
            if st.cur is not None:
                st.bars.append(st.cur)
                await self._scan(pool, ticker, cfg, st, event)
            st.cur_bucket = bucket
            st.cur = _Bar(bucket, price, price, price, price)
        else:
            bar = st.cur
            if bar is not None:
                bar.h = max(bar.h, price)
                bar.l = min(bar.l, price)
                bar.c = price

    async def _seed(
        self,
        pool: asyncpg.Pool,
        ticker: str,
        st: _SessionState,
        event: PriceUpdatedEvent,
    ) -> None:
        """Reconstruct today's already-elapsed completed 5m bars, so a mid-session start
        (or API restart) still sees a take-out that happened earlier this morning."""
        try:
            pfs = PriceFetchService(lambda: pool)
            ticks = await pfs.get_continuous_prices(ticker, st.session_date, TIMEZONE_PT)
            st.bars = _aggregate_completed_bars(
                ticks, exclude_bucket=_bucket_of(_minute_of_day_pt(event.timestamp))
            )
        except Exception as e:  # noqa: BLE001 — no warmup just means a slower stream warmup
            log_error(f"Scenario PRTHFB warmup failed: {e}")
            st.bars = []
        st.seeded = True
        log_info(f"PRTHFB seeded {ticker} {st.session_date}: {len(st.bars)} completed bars")

    async def _ensure_levels(self, pool: asyncpg.Pool, ticker: str, st: _SessionState) -> None:
        now = time.monotonic()
        if st.prev_high is not None and st.prev_low is not None and (now - st.levels_at) < 300.0:
            return
        repo = LevelRepository(pool)
        hi = await repo.get_level_by_name(ticker, "prior_rth_high")
        lo = await repo.get_level_by_name(ticker, "prior_rth_low")
        st.prev_high = float(hi["price"]) if hi else None
        st.prev_low = float(lo["price"]) if lo else None
        st.levels_at = now

    async def _scan(
        self,
        pool: asyncpg.Pool,
        ticker: str,
        cfg: PriorRthFailedBreakoutConfig,
        st: _SessionState,
        event: PriceUpdatedEvent,
    ) -> None:
        await self._ensure_levels(pool, ticker, st)
        split_min = _parse_min(cfg.split_pt)
        run_start_min = _parse_min(cfg.run_start_pt)
        min_move = _min_move_for(cfg, ticker)
        checks: list[tuple[str, Optional[float], bool]] = []
        if cfg.rth_level in ("high", "both"):
            checks.append(("high", st.prev_high, True))
        if cfg.rth_level in ("low", "both"):
            checks.append(("low", st.prev_low, False))

        for _side, level, is_high in checks:
            if level is None:
                continue
            formation = _detect_side(
                st.bars, level, is_high, cfg, split_min, run_start_min, min_move
            )
            if formation is None or formation.signature in st.fired:
                continue
            now = time.monotonic()
            if now - st.last_fire < cfg.cooldown_min * 60:
                continue
            st.fired.add(formation.signature)
            st.last_fire = now
            await self._fire(pool, ticker, event, formation)

    async def _fire(
        self,
        pool: asyncpg.Pool,
        ticker: str,
        event: PriceUpdatedEvent,
        f: _Formation,
    ) -> None:
        from services.native_alert_broadcast import broadcast_native_alert
        from services.notification_preferences import send_event_push, tts_enabled
        from services.pushover_service import in_quiet_window
        from services.tts_service import announce

        root = ticker.upper()
        dir_word = "SHORT" if f.side == "high" else "LONG"
        direction = "bearish" if f.side == "high" else "bullish"
        # Pipe-prefixed like other trade-alert sources: AlertCard strips the first two
        # segments (badge + tint carry side/direction) and renders the rest as the body.
        message = (
            f"{f.side}|{dir_word}|Failed {f.side} {f.level:.2f} · "
            f"run {f.run_pts:.0f}p · reclaim {_hhmm(f.reclaim_min)}"
        )
        spoken = f"{root} failed {f.side} breakout — {dir_word.lower()} reversal at {f.level:.0f}"
        metadata: dict[str, object] = {
            "detector": _SOURCE,
            "side": f.side,
            "level": f.level,
            "poke_extreme": f.poke_extreme,
            "run_pts": round(f.run_pts, 2),
            "take_out_min": f.take_out_min,
            "reclaim_min": f.reclaim_min,
            "held_bars": f.held_bars,
        }

        alert = TradeAlertRequest(
            ticker=ticker,
            source=_SOURCE,
            direction=direction,
            price=event.price,
            message=message,
            icons=_ICON,
            timestamp=event.timestamp,
            metadata=metadata,
        )
        try:
            alert_id, is_new = await TradeAlertService(pool).store_trade_alert(
                alert, publish_event=False
            )
        except Exception as e:  # noqa: BLE001
            log_error(f"Scenario PRTHFB store failed: {e}")
            return
        if not is_new:
            return

        if await tts_enabled(_EVENT_ID) and not in_quiet_window():
            announce(spoken, icons=_ICON)
        await send_event_push(_EVENT_ID, f"{root} failed {f.side} breakout", spoken)
        await broadcast_native_alert(
            alert_id=alert_id,
            ticker=ticker,
            source=_SOURCE,
            price=event.price,
            message=message,
            icons=_ICON,
            direction=direction,
            timestamp=event.timestamp,
        )
        log_info(
            f"PRTHFB FIRED {f.side} {root} lvl={f.level:.1f} run={f.run_pts:.0f}p "
            f"reclaim={_hhmm(f.reclaim_min)} -> {alert_id}"
        )
