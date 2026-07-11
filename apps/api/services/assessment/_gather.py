"""Async fact-gathering for one instrument's assessment — the ≤T bounded reads.

One path serves now (`at = now`) and historical (`at = chosen moment`): every query is
bounded `created_at ≤ at` (no look-ahead), and a bounded ~last-8h tick pull warms the
intraday MAs + covers recent price action without the skill's 3-day tick dump. Levels,
overlays and gaps are read at-or-before `at`; overlays that have no history are
reconstructed (TRCDIR from TRC alerts) or flagged unavailable (RSIDIR). Design:
plans/native-trade-setup-assessment.md.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Optional

import asyncpg

from constants.levels import CONFLUENCE_COMPUTED_MAS
from repositories.alerts import AlertRepository
from repositories.directional_states import DirectionalStateRepository
from repositories.gaps import GapRepository
from repositories.levels import LevelRepository
from repositories.zones import ZoneRepository
from schemas.confluence import ConfluenceConfig
from services.assessment._factors import AlertHit, DYNAMIC_MEAN_SOURCES, GapInfo, signed_bias
from services.price_fetch_service import PriceFetchService, get_price_fetch_service
from subscribers.confluence_detector_subscriber import (
    _age_minutes,
    _ALT_DAILY_SWAP_HOUR_PT,
    _bucket_start,
    _canonical_level_name,
    _dedup_rvw_levels,
    _DYNAMIC_SOURCES,
    _fvg_edges,
    _FVG_SOURCE,
    _IMA_SOURCE,
    _level_weight,
    _MaTracker,
    _rvw_centerline_db_name,
    _update_swing,
    NamedLevel,
    rvw_slope,
    ScoredLevel,
)
from utils.indicators import build_candles_from_ticks
from utils.instruments import get_rth_session, point_scale
from utils.logger import log_error
from utils.time import to_pt

# Enough wall-clock to warm the 1m-200-SMA (200 completed 1m bars) plus the recent window,
# even across the ~1h daily CME halt. A few thousand ticks — the "bounded pull", not 3 days.
_ASSESS_LOOKBACK_HOURS = 8

# TRCDIR is reconstructed from append-only TRC regime-flip alerts; before these dates no TRC
# alert history exists, so an earlier `at` is unavailable, not neutral.
_TRC_FLOOR: dict[str, date] = {"MNQ": date(2026, 6, 15), "MES": date(2026, 7, 9)}

# Recent directional sources folded into the Other-alerts factor, and how far back to look.
_ALERT_LOOKBACK_MIN = 60
_ALERT_FACTOR_SOURCES = frozenset(
    {"FVGREV", "FVGCBO", "LRCTAG", "HTFPVTSWP", "EMATAG", "CONF", "PRTHFB"}
)


def _swing_at(
    ticks: list[tuple[datetime, float]], approach: float
) -> tuple[
    Optional[float],
    Optional[float],
]:
    """The rolling swing (hi, lo) at the end of the tick window — the detector's `_update_swing`
    reversal-reset extremes, folded over the bounded ticks to reconstruct the approach state at
    `at`. Feeds the Approach factor's 'has price swung into the level' check."""
    if not ticks:
        return None, None
    hi = lo = ticks[0][1]
    for _, p in ticks:
        hi, lo = _update_swing(hi, lo, p, approach)
    return hi, lo


async def _recent_alert_hits(pool: asyncpg.Pool, ticker: str, at: datetime) -> list[AlertHit]:
    try:
        alerts = await AlertRepository(pool).get_trade_alerts_for_backtest(
            at - timedelta(minutes=_ALERT_LOOKBACK_MIN), at, ticker=ticker, alert_origin="live"
        )
    except Exception as e:  # noqa: BLE001 — the factor just reads "silent" if this fails
        log_error(f"Assessment alert read failed for {ticker}: {e}")
        return []
    hits: list[AlertHit] = []
    for a in alerts:
        src = (a.get("source") or "").upper()
        if src not in _ALERT_FACTOR_SOURCES:
            continue
        ts = a.get("timestamp")
        clock = to_pt(ts).strftime("%H:%M") if isinstance(ts, datetime) else "?"
        d = signed_bias(a.get("bias"))
        arrow = "↑" if d == 1 else ("↓" if d == -1 else "·")
        hits.append(AlertHit(src, d, f"{src} {arrow} {clock}"))
    return hits


def _time_to_min(t: time) -> int:
    return t.hour * 60 + t.minute


@dataclass
class InstrumentFacts:
    ticker: str
    at: datetime
    is_now: bool
    spot: Optional[float]
    scored_levels: list[ScoredLevel]
    ima_notes: list[str]
    vwap_note: Optional[str]
    rsi_dir: int
    trc_dir: int
    rsi_prov: str
    trc_prov: str
    trc_note: Optional[str]
    gaps: list[GapInfo] = field(default_factory=list)
    alert_hits: list[AlertHit] = field(default_factory=list)
    nearest_support: Optional[float] = None
    nearest_resistance: Optional[float] = None
    swing_hi: Optional[float] = None
    swing_lo: Optional[float] = None
    approach_threshold: float = 0.0
    near_band: float = 0.0
    minute_of_day_pt: int = 0
    rth_open: Optional[int] = None
    rth_close: Optional[int] = None
    contract_note: Optional[str] = None
    cfg: Optional[ConfluenceConfig] = None


async def _bounded_ticks(
    pfs: PriceFetchService, ticker: str, at: datetime
) -> list[tuple[datetime, float]]:
    start = at - timedelta(hours=_ASSESS_LOOKBACK_HOURS)
    try:
        return await pfs.get_continuous_prices_between(ticker, start, at)
    except Exception as e:  # noqa: BLE001 — no ticks just means degraded IMAs / no spot
        log_error(f"Assessment bounded tick pull failed for {ticker}: {e}")
        return []


def _recompute_imas(
    ticks: list[tuple[datetime, float]],
    at: datetime,
    spot: float,
    proximity: float,
    cfg: ConfluenceConfig,
) -> tuple[list[NamedLevel], list[str]]:
    """Rebuild the intraday MAs (value + slope) from the bounded ticks — mirrors the detector's
    _append_intraday_mas (per-level weight, weight-0 skip), at `at` instead of now. Returns
    (near-price weighted IMA levels, price-relation notes)."""
    named: list[NamedLevel] = []
    notes: list[str] = []
    for spec in CONFLUENCE_COMPUTED_MAS:
        tr = _MaTracker(spec)
        cur_bucket = _bucket_start(at, spec.bucket_min)
        completed = [(t, p) for (t, p) in ticks if t < cur_bucket]
        candles = build_candles_from_ticks(completed, spec.bucket_min)
        tr.seed([c for _, c in candles], cur_bucket, spot)
        if tr.value is None:
            continue
        weight = _level_weight(cfg, _IMA_SOURCE, spec.name)
        if weight == 0:
            continue
        if abs(tr.value - spot) <= proximity:
            named.append(NamedLevel(_IMA_SOURCE, spec.display, tr.value, weight, tr.slope))
        arrow = "↑" if tr.slope > 0 else ("↓" if tr.slope < 0 else "→")
        rel = "above" if spot > tr.value else "below"
        notes.append(f"{rel} {spec.display}{arrow}")
    return named, notes


async def _resolve_overlays(
    pool: asyncpg.Pool, ticker: str, at: datetime, is_now: bool, cfg: ConfluenceConfig
) -> tuple[int, int, str, str, Optional[str]]:
    """(rsi_dir, trc_dir, rsi_prov, trc_prov, trc_note). Live: read directional_states (neutral
    if stale). Historical: RSIDIR unavailable (no history), TRCDIR reconstructed from the last
    TRC flip ≤ at (or unavailable before the reconstruction floor)."""
    if is_now:
        repo = DirectionalStateRepository(pool)
        rsi_dir, rsi_prov = _live_overlay(await repo.get(ticker, "RSIDIR"), at, cfg)
        trc_dir, trc_prov = _live_overlay(await repo.get(ticker, "TRCDIR"), at, cfg)
        return rsi_dir, trc_dir, rsi_prov, trc_prov, None

    floor = _TRC_FLOOR.get(ticker.upper())
    if floor is not None and to_pt(at).date() < floor:
        return 0, 0, "unavailable", "unavailable", "TRC history begins later"
    trc_dir, trc_note = await _reconstruct_trc(pool, ticker, at)
    trc_prov = "reconstructed" if trc_dir != 0 else "unavailable"
    return 0, trc_dir, "unavailable", trc_prov, trc_note


def _live_overlay(row, at: datetime, cfg: ConfluenceConfig) -> tuple[int, str]:
    if row is None:
        return 0, "unavailable"
    created = row.get("created_at") if isinstance(row, dict) else getattr(row, "created_at", None)
    if created is not None:
        age_min = (at - created).total_seconds() / 60.0
        if age_min > cfg.overlay_stale_min:
            return 0, "unavailable"
    direction = row.get("direction") if isinstance(row, dict) else getattr(row, "direction", None)
    return signed_bias(direction), "live"


async def _reconstruct_trc(
    pool: asyncpg.Pool, ticker: str, at: datetime
) -> tuple[int, Optional[str]]:
    try:
        alerts = await AlertRepository(pool).get_trade_alerts_for_backtest(
            at - timedelta(days=7), at, ticker=ticker, alert_origin="live"
        )
    except Exception as e:  # noqa: BLE001 — reconstruction is best-effort
        log_error(f"TRC reconstruction failed for {ticker}: {e}")
        return 0, None
    trc = [a for a in alerts if (a.get("source") or "").upper() == "TRC"]
    if not trc:
        return 0, None
    latest = max(trc, key=lambda a: a["timestamp"])
    return signed_bias(latest.get("bias")), (
        f"from TRC @ {to_pt(latest['timestamp']).strftime('%H:%M')} PT"
    )


async def _unfilled_gaps(pool: asyncpg.Pool, ticker: str, at: datetime) -> list[GapInfo]:
    try:
        rows = await GapRepository(pool).get_history(
            ticker, start_date=(to_pt(at).date() - timedelta(days=14)), end_date=to_pt(at).date()
        )
    except Exception as e:  # noqa: BLE001
        log_error(f"Assessment gap read failed for {ticker}: {e}")
        return []
    out: list[GapInfo] = []
    for r in rows:
        created = r.get("created_at")
        filled = r.get("filled_at")
        if created is None or created > at:
            continue  # bounded ≤ at, no look-ahead
        if filled is not None and filled <= at:
            continue  # already filled as of at
        out.append(GapInfo(fill_price=float(r["fill_price"]), direction=r.get("direction")))
    return out


async def gather_instrument(
    pool: asyncpg.Pool, ticker: str, at: datetime, is_now: bool, cfg: ConfluenceConfig
) -> InstrumentFacts:
    scale = point_scale(ticker)
    proximity = cfg.proximity_pts * scale
    lv = LevelRepository(pool)

    pfs = get_price_fetch_service() or PriceFetchService(lambda: pool)
    ticks = await _bounded_ticks(pfs, ticker, at)
    spot = ticks[-1][1] if ticks else None

    named: list[NamedLevel] = []
    ima_notes: list[str] = []
    vwap_note: Optional[str] = None
    nearest_support: Optional[float] = None
    nearest_resistance: Optional[float] = None
    swing_hi: Optional[float] = None
    swing_lo: Optional[float] = None

    if spot is not None:
        confluence_sources = set(cfg.sources)
        level_rows = await lv.get_levels_at_time(ticker, at)
        rvw_rows: list[tuple[str, str, float]] = []
        for row in level_rows:
            src = str(row.get("source") or "").upper()
            if src not in confluence_sources:
                continue
            raw_name = str(row.get("name") or "")
            canonical = _canonical_level_name(src, raw_name)
            weight = _level_weight(cfg, src, canonical)
            if weight == 0:
                continue
            if src in _DYNAMIC_SOURCES:
                created = row.get("created_at")
                if (
                    isinstance(created, datetime)
                    and _age_minutes(created, at) > cfg.dynamic_level_max_age_min
                ):
                    continue
            price = float(row["price"])
            # Nearest on-side STRUCTURAL level (any distance) feeds the Approach factor.
            if src not in DYNAMIC_MEAN_SOURCES:
                if price <= spot and (nearest_support is None or price > nearest_support):
                    nearest_support = price
                elif price >= spot and (nearest_resistance is None or price < nearest_resistance):
                    nearest_resistance = price
            if abs(price - spot) > proximity:
                continue
            label = str(row.get("display_name") or raw_name or src)
            if src == "RVW":
                rvw_rows.append((raw_name, label, price))
            else:
                named.append(NamedLevel(src, label, price, weight))

        if rvw_rows:
            in_alt = to_pt(at).hour >= _ALT_DAILY_SWAP_HOUR_PT
            rvw_db = cfg.rvw_slope_deadband_pts * scale
            rvw_sc = cfg.rvw_slope_scale_pts * scale
            slope_cache: dict[str, Optional[float]] = {}
            for name_key, lbl, px in _dedup_rvw_levels(
                rvw_rows, spot, cfg.vwap_overlap_cluster_pts * scale, in_alt
            ):
                cline = _rvw_centerline_db_name(name_key, in_alt)
                if cline is not None and cline not in slope_cache:
                    slope_cache[cline] = await rvw_slope(
                        lv, ticker, cline, at, cfg.rvw_slope_lookback_min
                    )
                slp = slope_cache.get(cline) if cline is not None else None
                named.append(
                    NamedLevel(
                        "RVW",
                        lbl,
                        px,
                        _level_weight(cfg, "RVW", name_key),
                        slope=slp,
                        slope_deadband=rvw_db,
                        slope_scale=rvw_sc,
                    )
                )
                if vwap_note is None:
                    arrow = "↑" if (slp or 0) > 0 else ("↓" if (slp or 0) < 0 else "→")
                    vwap_note = f"VWAP {lbl}{arrow}"

        ima_named, ima_notes = _recompute_imas(ticks, at, spot, proximity, cfg)
        named.extend(ima_named)

        # FVG demand/supply computed levels (mirrors the detector's _append_fvg_levels), off zones
        # active at ≤ at — zone health is today's (updated in place), surfaced as a report caveat.
        w_demand = _level_weight(cfg, _FVG_SOURCE, "demand")
        w_supply = _level_weight(cfg, _FVG_SOURCE, "supply")
        if w_demand != 0 or w_supply != 0:
            zone_rows = await ZoneRepository(pool).get_zones_at_time(ticker, at)
            zones = [
                (
                    str(z["name"] or "").lower(),
                    float(z["top"]),
                    float(z["bottom"]),
                    float(z["health"]),
                )
                for z in zone_rows
            ]
            demand_edge, supply_edge = _fvg_edges(zones, spot, proximity, w_demand, w_supply)
            if demand_edge is not None:
                named.append(NamedLevel(_FVG_SOURCE, "Demand Zone", demand_edge, w_demand))
                if nearest_support is None or demand_edge > nearest_support:
                    nearest_support = demand_edge
            if supply_edge is not None:
                named.append(NamedLevel(_FVG_SOURCE, "Supply Zone", supply_edge, w_supply))
                if nearest_resistance is None or supply_edge < nearest_resistance:
                    nearest_resistance = supply_edge

        swing_hi, swing_lo = _swing_at(ticks, cfg.approach_pts * scale)

    scored = [n.scored() for n in named]

    rsi_dir, trc_dir, rsi_prov, trc_prov, trc_note = await _resolve_overlays(
        pool, ticker, at, is_now, cfg
    )
    gaps = await _unfilled_gaps(pool, ticker, at)
    alert_hits = await _recent_alert_hits(pool, ticker, at)

    at_pt = to_pt(at)
    rth = get_rth_session(at_pt.date(), ticker)

    return InstrumentFacts(
        ticker=ticker,
        at=at,
        is_now=is_now,
        spot=spot,
        scored_levels=scored,
        ima_notes=ima_notes,
        vwap_note=vwap_note,
        rsi_dir=rsi_dir,
        trc_dir=trc_dir,
        rsi_prov=rsi_prov,
        trc_prov=trc_prov,
        trc_note=trc_note,
        gaps=gaps,
        alert_hits=alert_hits,
        nearest_support=nearest_support,
        nearest_resistance=nearest_resistance,
        swing_hi=swing_hi,
        swing_lo=swing_lo,
        approach_threshold=cfg.approach_pts * scale,
        near_band=proximity,
        minute_of_day_pt=at_pt.hour * 60 + at_pt.minute,
        rth_open=_time_to_min(rth[0]) if rth else None,
        rth_close=_time_to_min(rth[1]) if rth else None,
        cfg=cfg,
    )
