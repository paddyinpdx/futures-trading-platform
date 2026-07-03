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
from typing import Callable, Optional, cast

import asyncpg

from constants.levels import CONFLUENCE_COMPUTED_MAS, ComputedMaSpec
from constants.market import TIMEZONE_PT
from events.types import PriceUpdatedEvent
from repositories.directional_states import DirectionalStateRepository
from repositories.levels import LevelRepository
from repositories.system_settings import SystemSettingsRepository
from schemas.alerts import TradeAlertRequest
from schemas.confluence import ConfluenceConfig
from services.alerts.trade_alert_service import TradeAlertService
from services.confluence_settings import load_confluence_config
from services.price_fetch_service import PriceFetchService
from utils.indicators import build_candles_from_ticks, compute_ema, compute_sma
from utils.instruments import point_scale
from utils.logger import log_error, log_info
from utils.ticker import normalize_ticker
from utils.time import to_pt, today_pt

# Dynamic sources move every bar — a stale one votes nothing (max-age gate).
# MA is exempt despite re-emitting: moving-averages.pine fires on a 4h cadence
# (timeframe.change('240')), far longer than dynamic_level_max_age_min, and daily
# MAs barely move intraday — so it's session-cadence like KDL/VPL, not per-bar.
_DYNAMIC_SOURCES = {"RVW", "2DVW"}
_GRADE_RANK = {"B": 0, "B+": 1, "A": 2, "A+": 3}

# Intraday MAs (1m 200 SMA, 5m 21 EMA) are computed HERE from the live price stream —
# never TradingView-sourced, never in the levels table. Warmup pulls enough history to
# seed the longest MA; slope is the MA delta over _IMA_SLOPE_LOOKBACK completed bars.
_IMA_SOURCE = "IMA"
_IMA_WARMUP_DAYS = 10  # matches the FVGREV trend-filter floor; one-time per ticker
_IMA_SLOPE_LOOKBACK = 3  # bars back for the slope delta (tune when weighting lands)
_IMA_CLOSES_MARGIN = 30  # keep this many completed bars beyond `period`

_EVAL_INTERVAL_S = 5.0  # throttle: at most one evaluation per ticker per 5s
_CFG_TTL_S = 30.0  # reload config at most this often
# Heartbeat for the "why no setup" state line — emitted on a grade-bucket change or
# at most once per this interval per ticker, so a flat market still shows liveness +
# the blocking reason without spamming INFO on every 5s eval.
_STATE_LOG_S = 600.0
# During 21:00–00:00 PT the freshly-reset 21:00 daily VWAP has meaninglessly tight σ
# bands, so the detector swaps in the mature 15:00-anchored daily (rvw_dalt) instead.
_ALT_DAILY_SWAP_HOUR_PT = 21


def _age_minutes(created: datetime, now: datetime) -> float:
    return (now - created.astimezone(timezone.utc)).total_seconds() / 60.0


def _bucket_start(ts: datetime, bucket_min: int) -> datetime:
    """Floor a timestamp to its candle-bucket start (matches build_candles_from_ticks for
    intervals that divide 60, i.e. 1m/5m)."""
    return ts.replace(minute=(ts.minute // bucket_min) * bucket_min, second=0, microsecond=0)


class _MaTracker:
    """Rolling per-ticker state for one natively-computed intraday MA. Seeded once from
    warmup candles, then accumulated FORWARD from the price stream (one close per completed
    bar) — the EMATAG detector's pattern. `value` is the MA of completed bars; `slope` is its
    delta over _IMA_SLOPE_LOOKBACK bars."""

    __slots__ = ("spec", "closes", "cur_bucket", "cur_last", "value", "slope")

    def __init__(self, spec: ComputedMaSpec) -> None:
        self.spec = spec
        self.closes: list[float] = []
        self.cur_bucket: Optional[datetime] = None
        self.cur_last: float = 0.0
        self.value: Optional[float] = None
        self.slope: float = 0.0

    @property
    def _cap(self) -> int:
        return self.spec.period + _IMA_CLOSES_MARGIN

    def seed(self, closes: list[float], cur_bucket: datetime, cur_last: float) -> None:
        self.closes = closes[-self._cap :]
        self.cur_bucket = cur_bucket
        self.cur_last = cur_last
        self._recompute()

    def update(self, ts: datetime, price: float) -> None:
        b = _bucket_start(ts, self.spec.bucket_min)
        if self.cur_bucket is not None and b != self.cur_bucket:
            self.closes.append(self.cur_last)
            if len(self.closes) > self._cap:
                del self.closes[: -self._cap]
            self._recompute()
        self.cur_bucket = b
        self.cur_last = price

    def _recompute(self) -> None:
        if len(self.closes) < self.spec.period:
            self.value = None
            self.slope = 0.0
            return
        series = (
            compute_sma(self.closes, self.spec.period)
            if self.spec.ma_type == "SMA"
            else compute_ema(self.closes, self.spec.period)
        )
        self.value = series[-1]
        prev = series[-1 - _IMA_SLOPE_LOOKBACK] if len(series) > _IMA_SLOPE_LOOKBACK else None
        self.slope = self.value - prev if self.value is not None and prev is not None else 0.0


# Each rvw_* level name maps to a canonical VWAP anchor so an anchor's centerline + ±1σ
# bands collapse to one. The 15:00-anchored daily (rvw_dalt) shares the "daily" anchor
# with the 21:00 daily (rvw_d) — the time-swap keeps exactly one of the two.
_RVW_ANCHOR = {
    "d": "daily",
    "dalt": "daily",
    "w": "weekly",
    "m": "monthly",
    "q": "quarterly",
    "y": "yearly",
}


def _rvw_anchor(name_key: str) -> Optional[str]:
    """Canonical anchor id for an rvw_* level name (band suffix stripped), else None."""
    if not name_key.startswith("rvw_"):
        return None
    core = name_key.removeprefix("rvw_").removesuffix("_u1").removesuffix("_l1")
    return _RVW_ANCHOR.get(core)


# Anchor id → the LEVEL_SOURCES registry name (what the per-level config toggles on).
_ANCHOR_TO_REGISTRY = {
    "daily": "rvw_d",
    "weekly": "rvw_w",
    "monthly": "rvw_m",
    "quarterly": "rvw_q",
    "yearly": "rvw_y",
}


def _canonical_level_name(src: str, raw_name: str) -> str:
    """Map a stored level's raw `name` to its LEVEL_SOURCES registry key, so per-level
    enable/disable is checked at anchor granularity. Identity for static sources; RVW band
    variants (rvw_d_u1, rvw_dalt…) collapse to their anchor (rvw_d)."""
    if src == "RVW":
        anchor = _rvw_anchor(raw_name)
        if anchor is not None:
            return _ANCHOR_TO_REGISTRY.get(anchor, raw_name)
    return raw_name


def _dedup_rvw_levels(
    rvw_rows: list[tuple[str, str, float]],
    price: float,
    cluster_pts: float,
    in_alt_window: bool,
) -> list[tuple[str, str, float]]:
    """Reduce raw RVW level rows (name_key, display, price) to one representative per
    VWAP anchor, then merge anchors that overlap in price. Returns (registry_name, display,
    price) survivors — the registry name (rvw_d/w/m/q/y) drives the per-level weight lookup.
    See plans/confluence-vwap-dedup-and-daily-anchor-swap.md.

    - Time-swap: during 21:00–00:00 PT the freshly-reset 21:00 daily (rvw_d*) is dropped
      for the mature 15:00-anchored daily (rvw_dalt*); outside the window, the reverse.
      Both share the "daily" anchor, so only one survives regardless.
    - Per-anchor: keep the level nearest to price (its side sets the vote).
    - Overlap: greedily merge anchor reps within cluster_pts, keeping nearest to price.
    """
    best_per_anchor: dict[str, tuple[str, float]] = {}
    for name_key, display, lvl_price in rvw_rows:
        anchor = _rvw_anchor(name_key)
        if anchor is None:
            continue
        if anchor == "daily" and name_key.startswith("rvw_dalt") != in_alt_window:
            continue
        cur = best_per_anchor.get(anchor)
        if cur is None or abs(lvl_price - price) < abs(cur[1] - price):
            best_per_anchor[anchor] = (display, lvl_price)

    reps = sorted(
        (
            (_ANCHOR_TO_REGISTRY.get(anchor, anchor), display, lvl_price)
            for anchor, (display, lvl_price) in best_per_anchor.items()
        ),
        key=lambda ndp: ndp[2],
    )
    if cluster_pts <= 0 or len(reps) <= 1:
        return reps

    survivors: list[tuple[str, str, float]] = []
    cluster: list[tuple[str, str, float]] = [reps[0]]
    for rep in reps[1:]:
        if rep[2] - cluster[-1][2] <= cluster_pts:
            cluster.append(rep)
        else:
            survivors.append(min(cluster, key=lambda ndp: abs(ndp[2] - price)))
            cluster = [rep]
    survivors.append(min(cluster, key=lambda ndp: abs(ndp[2] - price)))
    return survivors


@dataclass(frozen=True)
class ScoredLevel:
    """One near-price level fed to the scorer. `weight` is the operator's per-level importance
    (default 1.0); `slope` is the level's slope in pts/bar (None for levels that don't carry one —
    only the natively-computed intraday MAs do today)."""

    source: str
    price: float
    weight: float = 1.0
    slope: Optional[float] = None


def _slope_factor(slope: float, side: int, cfg: ConfluenceConfig) -> float:
    """Continuous multiplier on a level's contribution from its slope RELATIVE to the side it
    votes. aligned = slope × side: >0 converging (MA moving into price) amplifies up to
    slope_max_factor, ≈0 flat = 1.0, <0 diverging attenuates toward 0. A slow MA's slope is a
    trustworthy direction signal, so the ramp is gentle and bounded."""
    aligned = slope * side
    if abs(aligned) <= cfg.slope_deadband_pts:
        return 1.0
    excess = aligned - (cfg.slope_deadband_pts if aligned > 0 else -cfg.slope_deadband_pts)
    return max(0.0, min(cfg.slope_max_factor, 1.0 + excess / cfg.slope_scale_pts))


def _side_and_factor(
    price: float, lvl_price: float, slope: Optional[float], cfg: ConfluenceConfig
) -> tuple[int, float]:
    """A level's approach side (below price → +1 long, above → −1 short, at → 0) and its slope
    multiplier — the single rule shared by the scorer and the payload's weight annotation."""
    side = 1 if lvl_price < price else (-1 if lvl_price > price else 0)
    factor = (
        _slope_factor(slope, side, cfg)
        if cfg.use_slope_weighting and slope is not None and side != 0
        else 1.0
    )
    return side, factor


@dataclass(frozen=True)
class NamedLevel:
    """A near-price level the detector collected — carries the display label (for the payload)
    on top of the scoring fields. Converted to ScoredLevel for score_confluence."""

    source: str
    label: str
    price: float
    weight: float = 1.0
    slope: Optional[float] = None

    def scored(self) -> "ScoredLevel":
        return ScoredLevel(self.source, self.price, self.weight, self.slope)


def _level_weight(cfg: ConfluenceConfig, source: str, name: str) -> float:
    """Operator's per-level weight override (registry name → weight); absent = 1.0."""
    grp = cfg.sources.get(source)
    return grp.weights.get(name, 1.0) if grp else 1.0


@dataclass
class ConfluenceScore:
    net: float
    total: float
    grade: str
    setup_dir: int  # 1 long, -1 short, 0 none
    rsi_signed: int
    trc_signed: int
    conflict: bool
    should_fire: bool
    vwap_required_unmet: bool = False
    contributing: list[dict[str, object]] = field(default_factory=list)

    @property
    def dir_word(self) -> str:
        return "LONG" if self.setup_dir == 1 else ("SHORT" if self.setup_dir == -1 else "")


def score_confluence(
    price: float,
    levels: list[ScoredLevel],
    cfg: ConfluenceConfig,
    rsi_dir: int,
    trc_dir: int,
) -> ConfluenceScore:
    """Pure scoring — no I/O. `levels` are already filtered to enabled + fresh sources. Each
    level contributes weight × side × slope_factor to its source; sources are capped, then summed
    to the net. rsi_dir / trc_dir are -1/0/1 (caller resolves staleness + the use_*_overlay
    toggles; pass 0 to omit). With all weights 1.0 and slope weighting off, this reduces exactly
    to the prior integer vote model."""
    per_source: dict[str, float] = {}
    for lvl in levels:
        side, factor = _side_and_factor(price, lvl.price, lvl.slope, cfg)
        if side == 0:
            continue
        per_source[lvl.source] = per_source.get(lvl.source, 0.0) + lvl.weight * side * factor

    cap = cfg.per_source_vote_cap
    net = 0.0
    contributing: list[dict[str, object]] = []
    for src, raw in sorted(per_source.items()):
        if abs(raw) < 1e-9:
            continue
        vote = max(-cap, min(cap, raw))
        net += vote
        contributing.append(
            {"source": src, "vote": round(vote, 2), "side": "long" if vote > 0 else "short"}
        )

    net_dir = 1 if net > 1e-9 else (-1 if net < -1e-9 else 0)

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

    rvw_vote = per_source.get("RVW", 0.0)
    vwap_present = rvw_vote * setup_dir > 0  # RVW vote agrees in sign with the setup side
    vwap_required_unmet = cfg.require_vwap_for_grade and setup_dir != 0 and not vwap_present

    return ConfluenceScore(
        net=net,
        total=total,
        grade=grade,
        setup_dir=setup_dir,
        rsi_signed=rsi_signed,
        trc_signed=trc_signed,
        conflict=conflict,
        should_fire=(
            qualifies_grade and dir_allowed and setup_dir != 0 and not vwap_required_unmet
        ),
        vwap_required_unmet=vwap_required_unmet,
        contributing=contributing,
    )


class _TickerState:
    __slots__ = ("armed", "last_alert_px", "last_grade", "last_state_log", "ima", "ima_seeded")

    def __init__(self) -> None:
        self.armed: bool = True
        self.last_alert_px: Optional[float] = None
        self.last_grade: Optional[str] = None
        self.last_state_log: float = 0.0
        self.ima: dict[str, _MaTracker] = {}
        self.ima_seeded: bool = False


class ConfluenceDetectorSubscriber:
    """Price-stream detector that fires advisory CONF confluence notifications."""

    def __init__(self, get_db_pool: Callable[[], Optional[asyncpg.Pool]]) -> None:
        self.get_db_pool = get_db_pool
        self._state: dict[str, _TickerState] = {}
        self._cfg: Optional[ConfluenceConfig] = None
        self._cfg_loaded_at: float = 0.0
        self._last_eval: dict[str, float] = {}
        self._cfg_note: Optional[str] = None
        self._noted_cfg: Optional[ConfluenceConfig] = None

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

    async def _maintain_intraday_mas(
        self, st: _TickerState, ticker: str, pool: asyncpg.Pool, event: PriceUpdatedEvent
    ) -> None:
        try:
            if not st.ima_seeded:
                await self._seed_intraday_mas(st, ticker, pool, event.timestamp, event.price)
            else:
                for tr in st.ima.values():
                    tr.update(event.timestamp, event.price)
        except Exception as e:  # noqa: BLE001 — MA compute must never break the price stream
            log_error(f"Confluence IMA maintain failed: {e}")

    async def _seed_intraday_mas(
        self, st: _TickerState, ticker: str, pool: asyncpg.Pool, now: datetime, price: float
    ) -> None:
        prices: list[tuple[datetime, float]] = []
        try:
            pfs = PriceFetchService(lambda: pool)
            prices = await pfs.get_continuous_prices(
                ticker, today_pt(), TIMEZONE_PT, warmup_days=_IMA_WARMUP_DAYS
            )
        except Exception as e:  # noqa: BLE001 — no warmup just means a slower stream warmup
            log_error(f"Confluence IMA warmup fetch failed: {e}")

        st.ima = {}
        for spec in CONFLUENCE_COMPUTED_MAS:
            tr = _MaTracker(spec)
            cur_bucket = _bucket_start(now, spec.bucket_min)
            # Exclude the in-progress bucket so the developing bar isn't double-counted when
            # the stream appends its true close on the next bucket roll.
            completed = [(t, p) for (t, p) in prices if t < cur_bucket]
            candles = build_candles_from_ticks(completed, spec.bucket_min)
            tr.seed([c for _, c in candles], cur_bucket, price)
            st.ima[spec.name] = tr
        st.ima_seeded = True
        ready = [s.name for s in CONFLUENCE_COMPUTED_MAS if st.ima[s.name].value is not None]
        log_info(f"CONF IMA seeded {ticker}: ready={ready or 'none (warming from stream)'}")

    def _append_intraday_mas(
        self,
        named: list[NamedLevel],
        st: _TickerState,
        cfg: ConfluenceConfig,
        price: float,
        proximity: float,
        enabled_sources: set[str],
    ) -> None:
        if _IMA_SOURCE not in enabled_sources:
            return
        grp = cfg.sources.get(_IMA_SOURCE)
        disabled = grp.disabled_levels if grp else []
        for spec in CONFLUENCE_COMPUTED_MAS:
            tr = st.ima.get(spec.name)
            if tr is None or tr.value is None or spec.name in disabled:
                continue
            if abs(tr.value - price) <= proximity:
                named.append(
                    NamedLevel(
                        _IMA_SOURCE,
                        spec.display,
                        tr.value,
                        _level_weight(cfg, _IMA_SOURCE, spec.name),
                        tr.slope,
                    )
                )

    async def handle(self, event: PriceUpdatedEvent) -> None:
        # Live only — backtests replay PriceUpdatedEvent but have no level/price feed
        # in the confluence frame, and CONF is advisory (never affects trades).
        if event.time_context is not None or event.backtest_run_id is not None:
            return

        pool = self.get_db_pool()
        if pool is None:
            return

        ticker = normalize_ticker(event.ticker)

        try:
            cfg = await self._refresh_cfg(pool)
            if cfg is None or not cfg.enabled:
                self._note_config("no config loaded" if cfg is None else "disabled")
                return
            # Only build the multi-field enabled note when the config object actually
            # changed — within the 30s cache TTL it's the same instance every tick.
            if cfg is not self._noted_cfg:
                self._noted_cfg = cfg
                self._note_config(
                    f"enabled ticker={cfg.ticker} prox={cfg.proximity_pts}pt "
                    f"min_grade={cfg.min_grade} dir={cfg.alert_dir} "
                    f"rsi={cfg.use_rsi_overlay} trc={cfg.use_trc_overlay}"
                )
            if normalize_ticker(cfg.ticker) != ticker:
                return

            st = self._state.get(ticker)
            if st is None:
                st = _TickerState()
                self._state[ticker] = st

            # The intraday MAs are accumulated one close per completed bar, so their series
            # must see EVERY tick — maintain them before the scoring throttle (cheap after
            # the one-time warmup). Skipped entirely when the IMA group is disabled: no warmup
            # fetch, no per-bar recompute for votes nobody scores; a re-enable re-seeds fresh
            # (state cleared) rather than resuming with a gap of missed bars.
            ima_grp = cfg.sources.get(_IMA_SOURCE)
            if ima_grp is None or ima_grp.enabled:
                await self._maintain_intraday_mas(st, ticker, pool, event)
            elif st.ima_seeded:
                st.ima = {}
                st.ima_seeded = False

            # Throttle only the DB-querying scoring eval to once per _EVAL_INTERVAL_S.
            mono = time.monotonic()
            last = self._last_eval.get(ticker, 0.0)
            if mono - last < _EVAL_INTERVAL_S:
                return
            self._last_eval[ticker] = mono

            scale = point_scale(ticker)
            proximity = cfg.proximity_pts * scale
            cooldown = cfg.cooldown_pts * scale

            enabled_sources = {src for src, grp in cfg.sources.items() if grp.enabled}

            level_repo = LevelRepository(pool)
            near = await level_repo.get_levels_near_price(ticker, event.price, proximity)
            now = datetime.now(timezone.utc)

            named: list[NamedLevel] = []
            rvw_rows: list[tuple[str, str, float]] = []
            for row in near:
                src = (row.get("source") or "").upper()
                if src not in enabled_sources:
                    continue
                raw_name = str(row.get("name") or "")
                canonical = _canonical_level_name(src, raw_name)
                if canonical in cfg.sources[src].disabled_levels:
                    continue
                if src in _DYNAMIC_SOURCES:
                    created = row.get("timestamp")
                    if (
                        isinstance(created, datetime)
                        and _age_minutes(created, now) > cfg.dynamic_level_max_age_min
                    ):
                        continue
                label = row.get("display_name") or row.get("name") or src
                if src == "RVW":
                    rvw_rows.append((raw_name, str(label), float(row["price"])))
                else:
                    named.append(
                        NamedLevel(
                            src, str(label), float(row["price"]), _level_weight(cfg, src, canonical)
                        )
                    )

            # RVW anchors are collapsed to one level each (nearest to price) and overlapping
            # anchors merged, so no single VWAP — or a stack of post-reset overlaps — dominates
            # the RVW vote or clutters the payload. The 21:00 daily is swapped for the mature
            # 15:00-anchored daily during 21:00–00:00 PT. The survivor's registry name drives
            # its per-level weight.
            if rvw_rows:
                in_alt_window = to_pt(now).hour >= _ALT_DAILY_SWAP_HOUR_PT
                for name_key, lbl, px in _dedup_rvw_levels(
                    rvw_rows, event.price, cfg.vwap_overlap_cluster_pts * scale, in_alt_window
                ):
                    named.append(NamedLevel("RVW", lbl, px, _level_weight(cfg, "RVW", name_key)))

            # Natively-computed intraday MAs (IMA) within proximity — honoring the IMA source
            # enable + per-level toggles. Their slope multiplies the vote when use_slope_weighting.
            self._append_intraday_mas(named, st, cfg, event.price, proximity, enabled_sources)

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
                event.price, [n.scored() for n in named], cfg, rsi_dir, trc_dir
            )

            qualifies = score.should_fire
            moved = (
                st.last_alert_px is None
                or cooldown <= 0
                or abs(event.price - st.last_alert_px) >= cooldown
            )
            fired = qualifies and st.armed and moved
            if fired:
                st.last_alert_px = event.price
                st.armed = False
                await self._fire(pool, ticker, event, cfg, score, named, st)
            elif not qualifies:
                st.armed = True

            self._maybe_log_state(ticker, event.price, named, score, cfg, mono, st, moved, fired)
        except Exception as e:  # noqa: BLE001 — detection must never break the price stream
            log_error(f"Confluence detector error: {e}")

    def _note_config(self, note: str) -> None:
        """Log the detector's config posture once per change (disabled / enabled + key
        thresholds). Explains the common 'no setups' case (CONF simply off) without
        re-logging on every 5s eval."""
        if note != self._cfg_note:
            self._cfg_note = note
            log_info(f"CONF config: {note}")

    @staticmethod
    def _no_fire_reason(
        score: ConfluenceScore, cfg: ConfluenceConfig, armed: bool, moved: bool
    ) -> str:
        if score.setup_dir == 0:
            return "no directional confluence"
        if score.vwap_required_unmet:
            return "no VWAP level on setup side (VWAP required for grade)"
        if _GRADE_RANK[score.grade] < _GRADE_RANK[cfg.min_grade]:
            return f"grade {score.grade} < min {cfg.min_grade}"
        if not score.should_fire:
            return f"{score.dir_word} blocked by alert_dir={cfg.alert_dir}"
        if not armed:
            return "disarmed (awaiting drop below grade to re-arm)"
        if not moved:
            return "within cooldown of last alert"
        return "eligible"

    def _maybe_log_state(
        self,
        ticker: str,
        price: float,
        named: list[NamedLevel],
        score: ConfluenceScore,
        cfg: ConfluenceConfig,
        mono: float,
        st: _TickerState,
        moved: bool,
        fired: bool,
    ) -> None:
        """One throttled line explaining the current confluence state — emitted on a
        grade-bucket change or every _STATE_LOG_S, whichever first. Surfaces near-level
        starvation / stale sources (the usual reason nothing fires) at a glance."""
        if not ((mono - st.last_state_log) >= _STATE_LOG_S or st.last_grade != score.grade):
            return
        st.last_state_log = mono
        st.last_grade = score.grade
        if fired:
            return  # the CONF FIRED line already carries this tick

        votes = (
            ", ".join(f"{c['source']}{cast(float, c['vote']):+g}" for c in score.contributing)
            or "none"
        )
        overlays = ""
        if score.rsi_signed:
            overlays += f" RSI{'+' if score.rsi_signed > 0 else '-'}"
        if score.trc_signed:
            overlays += " TRC-"
        log_info(
            f"CONF {ticker}@{price:.0f}: {len(named)} near [{votes}] "
            f"net {score.net:+g} total {score.total:g} {score.grade}{overlays} — "
            f"{self._no_fire_reason(score, cfg, st.armed, moved)}{self._ima_log_segment(st)}"
        )

    @staticmethod
    def _ready_imas(st: _TickerState) -> list[tuple[ComputedMaSpec, float, float]]:
        """The computed intraday MAs that have a value (seeded + enough bars), as
        (spec, value, slope) — the shared readiness filter for the heartbeat log and the fired
        payload, with value already narrowed off Optional."""
        return [
            (spec, tr.value, tr.slope)
            for spec in CONFLUENCE_COMPUTED_MAS
            if (tr := st.ima.get(spec.name)) is not None and tr.value is not None
        ]

    @classmethod
    def _ima_log_segment(cls, st: _TickerState) -> str:
        """Intraday-MA value + slope for the heartbeat — the calibration data for the coming
        slope-weighting (shown regardless of proximity)."""
        parts = [
            f"{spec.name}@{value:.0f}(slope{slope:+.1f})"
            for spec, value, slope in cls._ready_imas(st)
        ]
        return " | IMA " + " ".join(parts) if parts else ""

    @staticmethod
    def _weight_tag(lvl: NamedLevel, price: float, cfg: ConfluenceConfig) -> str:
        """A ` w2×sf1.3`-style annotation when a level's weight ≠ 1 or its slope factor is
        active — so the card shows why it counted more/less. Empty for a plain unit level."""
        _, factor = _side_and_factor(price, lvl.price, lvl.slope, cfg)
        tag = ""
        if abs(lvl.weight - 1.0) > 1e-9:
            tag += f" w{lvl.weight:g}"
        if abs(factor - 1.0) > 1e-9:
            tag += f"×sf{factor:.2f}"
        return tag

    async def _fire(
        self,
        pool: asyncpg.Pool,
        ticker: str,
        event: PriceUpdatedEvent,
        cfg: ConfluenceConfig,
        score: ConfluenceScore,
        named: list[NamedLevel],
        st: _TickerState,
    ) -> None:
        from services.notification_preferences import send_event_push, tts_enabled
        from services.pushover_service import in_quiet_window
        from services.tts_service import announce

        direction = "bullish" if score.setup_dir == 1 else "bearish"
        root = ticker.upper()

        # The inputs that drove the score, as name:value pairs for the alert body — each
        # near-level on the setup side carries its PRICE (there is no Levels page to look
        # it up), and the directional overlays carry their bias. Spoken text keeps names
        # only (prices are noise read aloud). A non-unit weight / active slope factor is
        # annotated so the card shows WHY a level counted more or less.
        pairs: list[str] = []
        spoken_names: list[str] = []
        seen: set[str] = set()
        for lvl in named:
            on_side = (score.setup_dir == 1 and lvl.price < event.price) or (
                score.setup_dir == -1 and lvl.price > event.price
            )
            if on_side and lvl.label not in seen:
                seen.add(lvl.label)
                pairs.append(
                    f"{lvl.label}:{lvl.price:.2f} ({lvl.source}{self._weight_tag(lvl, event.price, cfg)})"
                )
                spoken_names.append(lvl.label)
        if score.rsi_signed == 1:
            pairs.append(f"Adaptive RSI:{'bull' if score.setup_dir == 1 else 'bear'}")
            spoken_names.append("Adaptive RSI")
        elif score.rsi_signed == -1:
            pairs.append("Adaptive RSI:counter")
            spoken_names.append("Adaptive RSI counter")
        if score.trc_signed == -1:
            pairs.append("Trend Regime:counter")
            spoken_names.append("Trend Regime counter")
        # Trailing vote-breakdown segment: the per-source signed votes (capped) that drove
        # the net — the honest attribution the level:price pairs can't show (a source's vote
        # is aggregated across its levels, not per-level). Card/DB only; never spoken.
        if score.contributing:
            vote_summary = " ".join(
                f"{c['source']}{cast(float, c['vote']):+g}" for c in score.contributing
            )
            pairs.append(f"Σ {vote_summary} net{score.net:+g}")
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
            "intraday_ma": {
                spec.name: {"value": round(value, 2), "slope": round(slope, 2)}
                for spec, value, slope in self._ready_imas(st)
            },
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

        if await tts_enabled("trade_alerts.conf") and not in_quiet_window():
            announce(spoken, icons="🧩")

        await send_event_push(
            "trade_alerts.conf", f"{root} {score.grade} {score.dir_word} confluence", spoken
        )

        log_info(
            f"CONF FIRED {score.grade} {score.dir_word} {root}@{event.price:.0f} "
            f"(net {score.net:+d}, total {score.total}) -> {alert_id}"
        )
