"""Native confluence detector — the Keryx-side replacement for confluence-detector.pine.

Subscribes to PriceUpdatedEvent (LIVE ONLY — prod price feed). On each (throttled)
tick it reads the levels near price from the levels table, computes a signed
approach-side confluence vote per source (support below price → long, resistance
above → short; opposing votes cancel), folds in the Adaptive-RSI (RSIDIR) and
Trend-Regime (TRCDIR) directional overlays from directional_states, grades the net
confluence, and on a qualifying rising edge fires an advisory "CONF" alert.

ADVISORY ONLY: the alert is stored with publish_event=False (never publishes
TradeAlertStoredEvent, never qualifies, never opens a trade) and announced via TTS
(tts_confluence) + optional push. CONF is never in TRADE_ALERT_SOURCES.

Config is the operator-tweakable ConfluenceConfig (system_settings; dedicated
settings page). Design: plans/native-confluence-detector.md.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Optional

import asyncpg

from events.types import PriceUpdatedEvent
from repositories.directional_states import DirectionalStateRepository
from repositories.levels import LevelRepository
from repositories.system_settings import SystemSettingsRepository
from schemas.alerts import TradeAlertRequest
from schemas.confluence import ConfluenceConfig
from services.alerts.trade_alert_service import TradeAlertService
from services.confluence_settings import load_confluence_config
from utils.logger import log_error, log_info
from utils.ticker import normalize_ticker

# Map a level's source token → the ConfluenceConfig.sources field name.
_SOURCE_TO_TOGGLE = {
    "VPL": "vpl",
    "KDL": "kdl",
    "MA": "ma",
    "RVW": "rvw",
    "2DVW": "two_dvw",
}
# Dynamic sources move every bar — a stale one votes nothing (max-age gate).
# Static sources (KDL/VPL) are session-cadence and exempt.
_DYNAMIC_SOURCES = {"MA", "RVW", "2DVW"}
_GRADE_RANK = {"B": 0, "B+": 1, "A": 2, "A+": 3}

_EVAL_INTERVAL_S = 5.0  # throttle: at most one evaluation per ticker per 5s
_CFG_TTL_S = 30.0  # reload config at most this often


def _age_minutes(created: datetime, now: datetime) -> float:
    return (now - created.astimezone(timezone.utc)).total_seconds() / 60.0


@dataclass
class ConfluenceScore:
    net: int
    total: int
    grade: str
    setup_dir: int  # 1 long, -1 short, 0 none
    rsi_signed: int
    trc_signed: int
    conflict: bool
    should_fire: bool
    contributing: list[dict[str, object]] = field(default_factory=list)

    @property
    def dir_word(self) -> str:
        return "LONG" if self.setup_dir == 1 else ("SHORT" if self.setup_dir == -1 else "")


def score_confluence(
    price: float,
    levels: list[tuple[str, float]],
    cfg: ConfluenceConfig,
    rsi_dir: int,
    trc_dir: int,
) -> ConfluenceScore:
    """Pure scoring — no I/O. `levels` is (source, level_price) already filtered to
    enabled + fresh sources. rsi_dir / trc_dir are -1/0/1 (caller resolves staleness
    and the use_*_overlay toggles; pass 0 to omit)."""
    per_source: dict[str, int] = {}
    for src, lvl_price in levels:
        if lvl_price < price:
            per_source[src] = per_source.get(src, 0) + 1  # support below → long
        elif lvl_price > price:
            per_source[src] = per_source.get(src, 0) - 1  # resistance above → short

    cap = cfg.per_source_vote_cap
    net = 0
    contributing: list[dict[str, object]] = []
    for src, raw in sorted(per_source.items()):
        if raw == 0:
            continue
        vote = max(-cap, min(cap, raw))
        net += vote
        contributing.append({"source": src, "vote": vote, "side": "long" if vote > 0 else "short"})

    net_dir = 1 if net > 0 else (-1 if net < 0 else 0)

    rsi_present = rsi_dir != 0
    conflict = rsi_present and net_dir != 0 and rsi_dir != net_dir
    rsi_signed = 0 if not rsi_present else (-1 if conflict else 1)
    setup_dir = net_dir if net_dir != 0 else rsi_dir

    trc_counter = trc_dir != 0 and setup_dir != 0 and trc_dir != setup_dir
    trc_signed = -1 if trc_counter else 0

    total = abs(net) + rsi_signed + trc_signed

    if total >= cfg.grade_aplus:
        grade = "A+"
    elif total >= cfg.grade_a:
        grade = "A"
    elif total >= cfg.grade_bplus:
        grade = "B+"
    else:
        grade = "B"

    dir_allowed = (
        cfg.alert_dir == "Both"
        or (cfg.alert_dir == "Long only" and setup_dir == 1)
        or (cfg.alert_dir == "Short only" and setup_dir == -1)
    )
    qualifies_grade = _GRADE_RANK[grade] >= _GRADE_RANK[cfg.min_grade]

    return ConfluenceScore(
        net=net,
        total=total,
        grade=grade,
        setup_dir=setup_dir,
        rsi_signed=rsi_signed,
        trc_signed=trc_signed,
        conflict=conflict,
        should_fire=qualifies_grade and dir_allowed and setup_dir != 0,
        contributing=contributing,
    )


class _TickerState:
    __slots__ = ("armed", "last_alert_px")

    def __init__(self) -> None:
        self.armed: bool = True
        self.last_alert_px: Optional[float] = None


class ConfluenceDetectorSubscriber:
    """Price-stream detector that fires advisory CONF confluence notifications."""

    def __init__(self, get_db_pool: Callable[[], Optional[asyncpg.Pool]]) -> None:
        self.get_db_pool = get_db_pool
        self._state: dict[str, _TickerState] = {}
        self._cfg: Optional[ConfluenceConfig] = None
        self._cfg_loaded_at: float = 0.0
        self._last_eval: dict[str, float] = {}

    async def _refresh_cfg(self, pool: asyncpg.Pool) -> Optional[ConfluenceConfig]:
        now = time.monotonic()
        if self._cfg is not None and (now - self._cfg_loaded_at) < _CFG_TTL_S:
            return self._cfg
        try:
            self._cfg = await load_confluence_config(SystemSettingsRepository(pool))
        except Exception as e:  # noqa: BLE001 — config errors must not break the price stream
            log_error(f"Confluence: config load failed: {e}")
            return self._cfg
        self._cfg_loaded_at = now
        return self._cfg

    async def _resolve_overlay(
        self,
        repo: DirectionalStateRepository,
        ticker: str,
        source: str,
        stale_min: float,
        now: datetime,
    ) -> int:
        row = await repo.get(ticker, source)
        if row is None:
            return 0
        created = row["created_at"]
        if isinstance(created, datetime) and _age_minutes(created, now) > stale_min:
            return 0
        direction = row["direction"]
        return 1 if direction == "bull" else (-1 if direction == "bear" else 0)

    async def handle(self, event: PriceUpdatedEvent) -> None:
        # Live only — backtests replay PriceUpdatedEvent but have no level/price feed
        # in the confluence frame, and CONF is advisory (never affects trades).
        if event.time_context is not None or event.backtest_run_id is not None:
            return

        pool = self.get_db_pool()
        if pool is None:
            return

        ticker = normalize_ticker(event.ticker)
        mono = time.monotonic()
        last = self._last_eval.get(ticker, 0.0)
        if mono - last < _EVAL_INTERVAL_S:
            return
        self._last_eval[ticker] = mono

        try:
            cfg = await self._refresh_cfg(pool)
            if cfg is None or not cfg.enabled:
                return
            if normalize_ticker(cfg.ticker) != ticker:
                return

            is_nq = "NQ" in ticker.upper()
            scale = 1.0 if is_nq else 0.4
            proximity = cfg.proximity_pts * scale
            cooldown = cfg.cooldown_pts * scale

            enabled_sources = {
                src for src, fld in _SOURCE_TO_TOGGLE.items() if getattr(cfg.sources, fld)
            }

            level_repo = LevelRepository(pool)
            near = await level_repo.get_levels_near_price(ticker, event.price, proximity)
            now = datetime.now(timezone.utc)

            named: list[tuple[str, str, float]] = []
            for row in near:
                src = (row.get("source") or "").upper()
                if src not in enabled_sources:
                    continue
                if src in _DYNAMIC_SOURCES:
                    created = row.get("timestamp")
                    if (
                        isinstance(created, datetime)
                        and _age_minutes(created, now) > cfg.dynamic_level_max_age_min
                    ):
                        continue
                label = row.get("display_name") or row.get("name") or src
                named.append((src, str(label), float(row["price"])))

            rsi_dir = 0
            trc_dir = 0
            if cfg.use_rsi_overlay or cfg.use_trc_overlay:
                dir_repo = DirectionalStateRepository(pool)
                if cfg.use_rsi_overlay:
                    rsi_dir = await self._resolve_overlay(
                        dir_repo, ticker, "RSIDIR", cfg.overlay_stale_min, now
                    )
                if cfg.use_trc_overlay:
                    trc_dir = await self._resolve_overlay(
                        dir_repo, ticker, "TRCDIR", cfg.overlay_stale_min, now
                    )

            score = score_confluence(
                event.price, [(s, p) for s, _, p in named], cfg, rsi_dir, trc_dir
            )

            st = self._state.get(ticker)
            if st is None:
                st = _TickerState()
                self._state[ticker] = st

            qualifies = score.should_fire
            moved = (
                st.last_alert_px is None
                or cooldown <= 0
                or abs(event.price - st.last_alert_px) >= cooldown
            )
            if qualifies and st.armed and moved:
                st.last_alert_px = event.price
                st.armed = False
                await self._fire(pool, ticker, event, cfg, score, named)
            elif not qualifies:
                st.armed = True
        except Exception as e:  # noqa: BLE001 — detection must never break the price stream
            log_error(f"Confluence detector error: {e}")

    async def _fire(
        self,
        pool: asyncpg.Pool,
        ticker: str,
        event: PriceUpdatedEvent,
        cfg: ConfluenceConfig,
        score: ConfluenceScore,
        named: list[tuple[str, str, float]],
    ) -> None:
        from services.pushover_service import in_quiet_window, send_push
        from services.tts_preferences import tts_enabled
        from services.tts_service import announce

        direction = "bullish" if score.setup_dir == 1 else "bearish"
        root = ticker.upper()

        # The inputs that drove the score, as name:value pairs for the alert body — each
        # near-level on the setup side carries its PRICE (there is no Levels page to look
        # it up), and the directional overlays carry their bias. Spoken text keeps names
        # only (prices are noise read aloud).
        pairs: list[str] = []
        spoken_names: list[str] = []
        seen: set[str] = set()
        for _src, label, lvl_price in named:
            on_side = (score.setup_dir == 1 and lvl_price < event.price) or (
                score.setup_dir == -1 and lvl_price > event.price
            )
            if on_side and label not in seen:
                seen.add(label)
                pairs.append(f"{label}:{lvl_price:.2f}")
                spoken_names.append(label)
        if score.rsi_signed == 1:
            pairs.append(f"Adaptive RSI:{'bull' if score.setup_dir == 1 else 'bear'}")
            spoken_names.append("Adaptive RSI")
        elif score.rsi_signed == -1:
            pairs.append("Adaptive RSI:counter")
            spoken_names.append("Adaptive RSI counter")
        if score.trc_signed == -1:
            pairs.append("Trend Regime:counter")
            spoken_names.append("Trend Regime counter")
        if not pairs:
            pairs.append("confluence:—")
            spoken_names.append("confluence")

        # Stored payload: pipe-delimited GRADE|DIR|name:price|name:price|… — the AlertCard
        # reads GRADE for the badge, drops GRADE+DIR (shown by badge + tint), and renders
        # the name:price pairs as the body. Spoken/push text is a readable sentence.
        message = f"{score.grade}|{score.dir_word}|" + "|".join(pairs)
        spoken = f"{root} {score.grade} {score.dir_word} confluence — " + ", ".join(spoken_names)
        metadata: dict[str, object] = {
            "detector": "CONF",
            "grade": score.grade,
            "total": score.total,
            "net": score.net,
            "setup_dir": score.dir_word,
            "rsi_signed": score.rsi_signed,
            "trc_signed": score.trc_signed,
            "conflict": score.conflict,
            "proximity_pts": cfg.proximity_pts,
            "contributing": score.contributing,
            "inputs": pairs,
        }

        alert = TradeAlertRequest(
            ticker=ticker,
            source="CONF",
            direction=direction,
            price=event.price,
            message=message,
            icons="🧩",
            timestamp=event.timestamp,
            metadata=metadata,
        )
        try:
            # publish_event=False → advisory only; never reaches the qualifier / trade path.
            alert_id, is_new = await TradeAlertService(pool).store_trade_alert(
                alert, publish_event=False
            )
        except Exception as e:  # noqa: BLE001
            log_error(f"Confluence store failed: {e}")
            return
        if not is_new:
            return

        if await tts_enabled("tts_confluence") and not in_quiet_window():
            announce(spoken, icons="🧩")

        if cfg.push_mode != "Off":
            priority = 2 if cfg.push_mode == "P2" else 1
            await send_push(
                title=f"{root} {score.grade} {score.dir_word} confluence",
                message=spoken,
                channel="alerts",
                priority=priority,
                bypass_quiet_downgrade=cfg.push_mode == "P1!",
            )

        log_info(
            f"CONF FIRED {score.grade} {score.dir_word} {root}@{event.price:.0f} "
            f"(net {score.net:+d}, total {score.total}) -> {alert_id}"
        )
