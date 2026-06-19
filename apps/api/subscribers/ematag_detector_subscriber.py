"""Native EMATAG detector — 5m EMA-tag trend-continuation entries off the price stream.

Subscribes to PriceUpdatedEvent (live AND backtest). Maintains a rolling 5m-bar
EMA/slope state per ticker, seeded once from warmup history then accumulated
FORWARD from the event stream only (no lookahead), and emits an EMATAG trade
alert when price tags the 5m 21 EMA — or the 8 EMA on steep slopes — in a hard
trend. The alert flows through the normal qualify→open pipeline via
TradeAlertService.store_trade_alert (which the qualifier's EMATAG cooldown gate
then debounces to one position at a time).

Same code path in live and backtest — only the warmup source differs (the
backtester replays PriceUpdatedEvent, so detection runs identically).

Design + validated dials: plans/native-ema-tag-trend-continuation.md.
"""

from __future__ import annotations

from datetime import datetime
from typing import Callable, Optional

import asyncpg

from events.types import PriceUpdatedEvent
from schemas.alerts import TradeAlertRequest
from schemas.trading_profiles import EMATagAlertConfig, ProfileSettings
from services.alerts.trade_alert_service import TradeAlertService
from services.profile_config import ProfileConfigService
from utils.indicators import build_candles_from_ticks, compute_ema
from utils.logger import log_error, log_info
from utils.time import to_pt

_EMA_FAST = 8
_EMA_SLOW = 21
_EMA8_SLOPE_BARS = 3  # 8-EMA flatness slope lookback (sniff default)
_BUCKET_MIN = 5
_MAX_CLOSES = 300  # rolling cap; 21-EMA is fully converged well within this

# Bump on ANY change to the detection logic below (tag/arm/slope rules, bar
# building, warmup). The EMATAG prime fingerprint includes this, so a code change
# correctly invalidates every primed backtest batch. See services/ematag_prime.py
# and plans/ematag-backtest-prime-guard.md.
EMATAG_DETECTOR_VERSION = 1


def _bucket_start(ts: datetime) -> datetime:
    return ts.replace(minute=(ts.minute // _BUCKET_MIN) * _BUCKET_MIN, second=0, microsecond=0)


class _TickerState:
    __slots__ = (
        "closes",
        "cur_bucket",
        "cur_last",
        "ema21",
        "ema8",
        "slope21",
        "ema8_slope",
        "armed_long",
        "armed_short",
        "seeded",
        "last_fire_long",
        "last_fire_short",
        "log_regime",
        "log_tag_fast",
        "log_armed_long",
        "log_armed_short",
    )

    def __init__(self) -> None:
        self.closes: list[float] = []
        self.cur_bucket: Optional[datetime] = None
        self.cur_last: float = 0.0
        self.ema21: Optional[float] = None
        self.ema8: Optional[float] = None
        self.slope21: float = 0.0
        self.ema8_slope: float = 0.0
        self.armed_long: bool = False
        self.armed_short: bool = False
        self.seeded: bool = False
        # Per-direction last-fire time — debounces the burst of re-tags a steep
        # trend produces into one entry per cooldown window (the engine's gate-D
        # SQL can't see cache-only backtest trades, so we throttle at the source).
        self.last_fire_long: Optional[datetime] = None
        self.last_fire_short: Optional[datetime] = None
        # Last-logged state, so INFO logging fires only on transitions (never per-tick).
        self.log_regime: str = "flat"
        self.log_tag_fast: bool = False
        self.log_armed_long: bool = False
        self.log_armed_short: bool = False


class EMATagDetectorSubscriber:
    """Price-stream detector that emits EMATAG trade alerts."""

    def __init__(
        self,
        get_db_pool: Callable[[], Optional[asyncpg.Pool]],
        get_profile_config_service: Callable[[], Optional[ProfileConfigService]],
    ) -> None:
        self.get_db_pool = get_db_pool
        self.get_profile_config_service = get_profile_config_service
        self._state: dict[str, _TickerState] = {}
        self._cfg: Optional[EMATagAlertConfig] = None
        self._position_ticker: Optional[str] = None
        self._cfg_bucket: Optional[datetime] = None

    async def _refresh_cfg(self, bucket: datetime) -> None:
        # Reload the EMATAG config at most once per 5m bar (config changes are rare,
        # and a per-tick profile fetch would be ~15k/day). Backtest resolution is
        # transparent — get_profile_settings() returns the run's override.
        if self._cfg_bucket == bucket:
            return
        svc = self.get_profile_config_service()
        if svc is None:
            self._cfg = None
            return
        try:
            settings: Optional[ProfileSettings] = await svc.get_profile_settings()
        except Exception as e:  # noqa: BLE001 — never let config errors break price flow
            log_error(f"EMATAG detector: profile load failed: {e}")
            self._cfg = None
            return
        self._cfg_bucket = bucket
        if settings is None:
            self._cfg = None
            return
        self._cfg = settings.qualification.alert_types.ematag
        self._position_ticker = settings.position.ticker

    def _recompute(self, st: _TickerState, slope_lookback: int) -> None:
        closes = st.closes
        if len(closes) < _EMA_SLOW + 1:
            st.ema21 = st.ema8 = None
            return
        e21 = compute_ema(closes, _EMA_SLOW)
        e8 = compute_ema(closes, _EMA_FAST)
        st.ema21 = e21[-1]
        st.ema8 = e8[-1]
        e21_cur = e21[-1]
        e21_prev = e21[-1 - slope_lookback] if len(e21) > slope_lookback else None
        st.slope21 = e21_cur - e21_prev if e21_cur is not None and e21_prev is not None else 0.0
        e8_cur = e8[-1]
        e8_prev = e8[-1 - _EMA8_SLOPE_BARS] if len(e8) > _EMA8_SLOPE_BARS else None
        st.ema8_slope = e8_cur - e8_prev if e8_cur is not None and e8_prev is not None else 0.0

    async def _warmup_closes(self, event: PriceUpdatedEvent, ticker: str) -> list[float]:
        # Backtest: warmup_prices ride on the TimeContext (downsampled 1/5min →
        # one clean close per 5m bar). Live: best-effort repo pull; if unavailable
        # the detector simply warms up from the live stream over ~2 hours.
        warmup = None
        if event.time_context is not None:
            warmup = event.time_context.warmup_prices
        if not warmup:
            return []
        candles = build_candles_from_ticks(warmup, _BUCKET_MIN)
        return [c for _, c in candles][-_MAX_CLOSES:]

    async def handle(self, event: PriceUpdatedEvent) -> None:
        ticker = event.ticker
        price = event.price
        ts = event.timestamp
        bucket = _bucket_start(ts)

        await self._refresh_cfg(bucket)
        cfg = self._cfg
        if cfg is None or not cfg.enabled:
            return
        if self._position_ticker and ticker != self._position_ticker:
            return

        st = self._state.get(ticker)
        if st is None:
            st = _TickerState()
            self._state[ticker] = st

        if not st.seeded:
            st.closes = await self._warmup_closes(event, ticker)
            st.seeded = True
            self._recompute(st, cfg.slope_lookback_bars)
            st.cur_bucket = bucket
            st.cur_last = price
            return

        # New 5m bucket → the previous bar closed at its last seen price.
        new_bucket = st.cur_bucket is not None and bucket != st.cur_bucket
        if new_bucket:
            st.closes.append(st.cur_last)
            if len(st.closes) > _MAX_CLOSES:
                del st.closes[:-_MAX_CLOSES]
            self._recompute(st, cfg.slope_lookback_bars)
            st.cur_bucket = bucket
        st.cur_last = price

        if st.ema21 is None:
            return

        # Steep-slope auto-switch: tag the 8 EMA when the trend is too steep to
        # retrace to the 21. Otherwise tag the 21.
        use_fast = cfg.steep_slope_pts > 0 and abs(st.slope21) >= cfg.steep_slope_pts
        tag_level = st.ema8 if use_fast else st.ema21
        if tag_level is None:
            return

        fast_ok_bull = st.ema8_slope >= -cfg.ema8_slope_tol
        fast_ok_bear = st.ema8_slope <= cfg.ema8_slope_tol
        hard_bull = st.slope21 >= cfg.slope_pts and fast_ok_bull
        hard_bear = st.slope21 <= -cfg.slope_pts and fast_ok_bear

        fire: Optional[str] = None
        if hard_bull:
            st.armed_short = False
            if price > tag_level + cfg.tag_dist:
                st.armed_long = True
            elif st.armed_long and price <= tag_level + cfg.tag_dist:
                fire, st.armed_long = "bullish", False
        elif hard_bear:
            st.armed_long = False
            if price < tag_level - cfg.tag_dist:
                st.armed_short = True
            elif st.armed_short and price >= tag_level - cfg.tag_dist:
                fire, st.armed_short = "bearish", False
        else:
            st.armed_long = st.armed_short = False

        if fire is not None:
            last = st.last_fire_long if fire == "bullish" else st.last_fire_short
            if last is None or (ts - last).total_seconds() / 60.0 >= cfg.cooldown_min:
                if fire == "bullish":
                    st.last_fire_long = ts
                else:
                    st.last_fire_short = ts
                await self._emit(event, ticker, price, ts, fire, st, use_fast)

        self._log_state(
            ticker, ts, price, st, cfg, hard_bull, hard_bear, use_fast, tag_level, new_bucket
        )

    def _log_state(
        self,
        ticker: str,
        ts: datetime,
        price: float,
        st: _TickerState,
        cfg: EMATagAlertConfig,
        hard_bull: bool,
        hard_bear: bool,
        use_fast: bool,
        tag_level: float,
        new_bucket: bool,
    ) -> None:
        """INFO-level visibility into what EMATAG sees — for the human-in-the-loop
        operator. Logs ONLY on state transitions (rare) plus a per-5m-bar heartbeat
        that speaks only while in a trend or armed, so flat/ranging sessions stay
        quiet. Never logs per tick. The 4H-200-SMA regime gate is a qualify-time
        filter (not visible here); it's logged separately when an alert is emitted.
        """
        regime = "BULL" if hard_bull else "BEAR" if hard_bear else "flat"
        tag = "8EMA" if use_fast else "21EMA"

        if regime != st.log_regime:
            if regime == "flat":
                log_info(
                    f"EMATAG {ticker} → trend ended (was {st.log_regime}, slope21 {st.slope21:+.0f})"
                )
            else:
                log_info(
                    f"EMATAG {ticker} → HARD {regime} (slope21 {st.slope21:+.0f}), tagging {tag}@{tag_level:.0f}"
                )
            st.log_regime = regime
        elif regime != "flat" and use_fast != st.log_tag_fast:
            log_info(
                f"EMATAG {ticker} → tag switch to {tag}@{tag_level:.0f} (slope21 {st.slope21:+.0f})"
            )
        st.log_tag_fast = use_fast

        if st.armed_long and not st.log_armed_long:
            log_info(
                f"EMATAG {ticker} armed LONG — price {price:.0f} cleared {tag_level:.0f}+{cfg.tag_dist:.0f}; awaiting pullback tag"
            )
        if st.armed_short and not st.log_armed_short:
            log_info(
                f"EMATAG {ticker} armed SHORT — price {price:.0f} broke {tag_level:.0f}-{cfg.tag_dist:.0f}; awaiting pullback tag"
            )
        st.log_armed_long, st.log_armed_short = st.armed_long, st.armed_short

        if new_bucket and (regime != "flat" or st.armed_long or st.armed_short):
            armed = "LONG" if st.armed_long else "SHORT" if st.armed_short else "no"
            dist = price - tag_level if regime == "BULL" else tag_level - price
            log_info(
                f"EMATAG {ticker} {to_pt(ts):%H:%M} {regime} slope21 {st.slope21:+.0f} "
                f"tag={tag}@{tag_level:.0f} price {price:.0f} ({dist:+.0f} to tag, need ≤{cfg.tag_dist:.0f}) armed={armed}"
            )

    async def _emit(
        self,
        event: PriceUpdatedEvent,
        ticker: str,
        price: float,
        ts: datetime,
        direction: str,
        st: _TickerState,
        use_fast: bool,
    ) -> None:
        # In a backtest replay the detector runs off the DOWNSAMPLED price stream
        # and emits unreliably, so backtest EMATAG must come from a primed backfill
        # batch (prime_ematag.py), never from here. Suppress emission whenever this
        # is a replayed event. Live (backtest_run_id is None) and the offline prime
        # path (also None — it drives handle() directly) still emit normally.
        # See plans/ematag-backtest-prime-guard.md.
        if event.backtest_run_id is not None:
            return
        pool = self.get_db_pool()
        if pool is None:
            return
        tagged = _EMA_FAST if use_fast else _EMA_SLOW
        alert = TradeAlertRequest(
            ticker=ticker,
            source="EMATAG",
            direction=direction,  # "bullish" | "bearish"
            price=price,
            message=f"EMATAG {direction} — tag {tagged}EMA (slope {st.slope21:+.0f})",
            icons="📈" if direction == "bullish" else "📉",
            timestamp=ts,
            metadata={
                "detector": "EMATAG",
                "tagged_ema": tagged,
                "steep": use_fast,
                "slope21": round(st.slope21, 1),
                "ema21": round(st.ema21, 2) if st.ema21 is not None else None,
                "ema8": round(st.ema8, 2) if st.ema8 is not None else None,
            },
        )
        try:
            service = TradeAlertService(pool)
            alert_id, is_new = await service.store_trade_alert(
                alert,
                time_context=event.time_context,
                backtest_run_id=event.backtest_run_id,
            )
            if is_new:
                log_info(
                    f"EMATAG FIRED {direction} {ticker}@{price:.0f} "
                    f"(tag {tagged}EMA, slope21 {st.slope21:+.0f}) -> {alert_id}"
                )
        except Exception as e:  # noqa: BLE001 — detection must never break the price stream
            log_error(f"EMATAG emit failed: {e}")
