"""DB-bound entry gates for confirmed HTF mean-reversion reversals.

The indicator confirms the reversal in-Pine; Keryx applies the two cross-cutting
context gates that need DB access (so they can't live in the indicator):

- **FVG-overlap** — skip a confirmed reversal when a same-direction FVGREV alert
  fired in the trailing window (don't stack a reversion onto a fresh FVG setup).
- **Source-dedup** — skip when a same-direction LRCTAG/HTFPVTSWP trade already
  opened in the trailing window.

Relocated from the deleted `services/htfmr/` state machine (`setup.check_fvg_overlap`
+ `monitor._dedup_blocks_trigger`); run by the qualifier for confirmed reversals.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Optional
from uuid import UUID

import asyncpg

from constants.market import PT_TZ
from repositories.alerts import AlertRepository
from repositories.trades import TradeRepository
from services.trading._dir_change_filter import HTF_MEAN_REVERSION_SOURCES
from utils.time import trading_date_for

if TYPE_CHECKING:
    from schemas.trading_profiles import EMATagRegimeGateSettings

# Lazy per-worker cache of the full higher-TF regime-slope series, keyed by
# (ticker, timeframe, period, lookback). Built once on first use (one wide price
# load, then bisect per lookup) rather than reloading ~50 warmup days per EMATAG
# alert. Value: (ts_list, slope_list, covered_from, covered_through). The cache is
# MODULE-level and survives across backtests in a warm worker, so a lookup must
# rebuild whenever its date falls OUTSIDE [covered_from, covered_through] in EITHER
# direction — a prior run may have built a series covering only a later window, and
# a backward lookup would otherwise bisect to idx<0 and silently fail-open.
from bisect import bisect_right

_regime_series_cache: dict[
    tuple[str, str, int, int], tuple[list[datetime], list[float], date, date]
] = {}
_REGIME_FORWARD_DAYS = 200  # how far ahead of the build anchor to load in one shot


def direction_blocks(enabled_directions: list[str], direction: str) -> bool:
    """True if this source may not open in the alert's direction.

    Exploits the HTF directional skew — e.g. LRCTAG longs are near-dead-weight
    while shorts carry the edge, so a bear-only config blocks bullish reversals.
    """
    return direction not in enabled_directions


async def fvg_overlap_blocks(
    db_pool: asyncpg.Pool,
    *,
    ticker: str,
    direction: str,
    alert_ts: datetime,
    lookback_hr: float,
) -> bool:
    """True if a same-direction FVGREV alert fired in the trailing `lookback_hr`."""
    if lookback_hr <= 0:
        return False
    window_start = alert_ts - timedelta(hours=lookback_hr)
    return await AlertRepository(db_pool).has_recent_directional_alert(
        source="FVGREV",
        ticker=ticker,
        bias=direction,
        window_start=window_start,
        window_end=alert_ts,
    )


async def _recent_same_direction_trade(
    db_pool: asyncpg.Pool,
    *,
    ticker: str,
    direction: str,
    alert_ts: datetime,
    window_min: float,
    sources: list[str],
    backtest_run_id: Optional[UUID],
) -> bool:
    """True if a same-direction trade from any of `sources` opened in the trailing
    `window_min` minutes. Scoped to `backtest_run_id` so live/BT and BT/BT pools
    don't cross-debounce. Shared by the HTF source-dedup and EMATAG cooldown gates."""
    if window_min <= 0:
        return False
    cutoff = alert_ts - timedelta(minutes=window_min)
    trade_direction = "long" if direction == "bullish" else "short"
    return await TradeRepository(db_pool).has_recent_trade_from_sources(
        ticker=ticker,
        direction=trade_direction,
        sources=sources,
        opened_after=cutoff,
        backtest_run_id=backtest_run_id,
    )


async def source_dedup_blocks(
    db_pool: asyncpg.Pool,
    *,
    ticker: str,
    direction: str,
    alert_ts: datetime,
    window_min: float,
    backtest_run_id: Optional[UUID],
) -> bool:
    """True if a same-direction LRCTAG/HTFPVTSWP trade opened in the trailing
    `window_min` minutes."""
    return await _recent_same_direction_trade(
        db_pool,
        ticker=ticker,
        direction=direction,
        alert_ts=alert_ts,
        window_min=window_min,
        sources=list(HTF_MEAN_REVERSION_SOURCES),
        backtest_run_id=backtest_run_id,
    )


async def _regime_sma_slope(
    db_pool: asyncpg.Pool,
    *,
    ticker: str,
    trading_date: date,
    timeframe: str,
    period: int,
    lookback_bars: int,
) -> Optional[float]:
    """Slope of the `period`-SMA on `timeframe` bars over `lookback_bars`, as of the
    session open (06:30 PT) of `trading_date`. No look-ahead (prices trimmed to the
    open). Cached per trading day. None if insufficient history.

    Computed on rollover-adjusted continuous prices; the slope (a difference of two
    SMA values) is invariant to a constant contract offset, so it is parity-safe in
    backtest without TimeContext."""
    key = (ticker, timeframe, period, lookback_bars)
    cached = _regime_series_cache.get(key)
    if cached is None or trading_date < cached[2] or trading_date > cached[3]:
        await _build_regime_series(db_pool, key, ticker, trading_date)
        cached = _regime_series_cache.get(key)
    if cached is None:
        return None

    ts_list, slope_list, _, _ = cached
    if not ts_list:
        return None
    open_pt = PT_TZ.localize(datetime.combine(trading_date, time(6, 30)))
    idx = bisect_right(ts_list, open_pt) - 1  # last regime bar at/before the open
    if idx < 0:
        return None
    return slope_list[idx]


async def _build_regime_series(
    db_pool: asyncpg.Pool,
    key: tuple[str, str, int, int],
    ticker: str,
    from_date: date,
) -> None:
    """Load one wide price window and build the full regime slope series for `key`."""
    import math

    from services.price_fetch_service import PriceFetchService
    from utils.indicators import build_candles_from_ticks, compute_sma, parse_timeframe_minutes

    _, timeframe, period, lookback_bars = key
    minutes = parse_timeframe_minutes(timeframe)
    warmup_days = math.ceil((period + lookback_bars) * minutes / (60 * 18)) + 6
    load_through = from_date + timedelta(days=_REGIME_FORWARD_DAYS)
    load_from = from_date - timedelta(days=warmup_days)

    pfs = PriceFetchService(lambda: db_pool)
    # Slow HTF indicator (>=1h bars): one hourly-aggregated query is bit-identical to
    # the tick build (the bar close is the last price in the bar either way) but loads
    # ~hundreds of rows, not millions. Parity-verified 2026-06-13 (max slope diff 0.000).
    if minutes >= 60:
        prices = await pfs.get_continuous_hourly_closes(ticker, load_from, load_through)
    else:
        prices = await pfs.get_continuous_prices(
            ticker, load_through, "US/Pacific", warmup_days=warmup_days + _REGIME_FORWARD_DAYS
        )
    candles = build_candles_from_ticks(prices, minutes)
    closes = [c for _, c in candles]
    sma = compute_sma(closes, period)
    bar = timedelta(minutes=minutes)
    ts_list: list[datetime] = []
    slope_list: list[float] = []
    for i in range(lookback_bars, len(candles)):
        cur, prev = sma[i], sma[i - lookback_bars]
        if cur is not None and prev is not None:
            ts_list.append(candles[i][0] + bar)  # bar CLOSE → no look-ahead at lookup
            slope_list.append(cur - prev)
    # covered_from = the first date the series can actually answer (after SMA+slope
    # warmup), so a backward lookup before it rebuilds instead of failing open.
    covered_from = ts_list[0].astimezone(PT_TZ).date() if ts_list else from_date
    _regime_series_cache[key] = (ts_list, slope_list, covered_from, load_through)


async def ematag_regime_flat_blocks(
    db_pool: asyncpg.Pool,
    *,
    ticker: str,
    alert_ts: datetime,
    cfg: "EMATagRegimeGateSettings",
) -> bool:
    """True if the higher-TF regime is too flat (|HTF-SMA slope| < `min_slope_pts`)
    to run EMATAG — it bleeds in chop, so a ranging HTF regime skips the entry.
    Fail-open: if the slope can't be computed, don't block."""
    if not cfg.enabled:
        return False
    slope = await _regime_sma_slope(
        db_pool,
        ticker=ticker,
        trading_date=trading_date_for(alert_ts),
        timeframe=cfg.sma_timeframe,
        period=cfg.sma_period,
        lookback_bars=cfg.slope_lookback_bars,
    )
    if slope is None:
        return False
    return abs(slope) < cfg.min_slope_pts


async def ematag_cooldown_blocks(
    db_pool: asyncpg.Pool,
    *,
    ticker: str,
    direction: str,
    alert_ts: datetime,
    cooldown_min: float,
    backtest_run_id: Optional[UUID],
) -> bool:
    """True if a same-direction EMATAG trade opened in the trailing `cooldown_min`
    minutes — the "full size at the first tag, one position at a time" debounce.
    The native detector fires on every pullback tag; this keeps EMATAG to one
    entry per trend leg (the validated sniff behavior)."""
    return await _recent_same_direction_trade(
        db_pool,
        ticker=ticker,
        direction=direction,
        alert_ts=alert_ts,
        window_min=cooldown_min,
        sources=["EMATAG"],
        backtest_run_id=backtest_run_id,
    )
