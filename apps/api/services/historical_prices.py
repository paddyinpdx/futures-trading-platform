"""
Historical Price Service

Single-responsibility module for fetching historical prices.
Used by backtester and data availability checker.

Prices must be pre-loaded in DB (via IBKR or Databento).
No implicit ticker mapping - caller specifies exactly what ticker it wants.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Optional

import pytz

from constants.market import PT_TZ
from domain.types import PriceTimestampRow
from repositories.prices import PriceRepository
from utils.instruments import get_rth_session

if TYPE_CHECKING:
    import asyncpg
from utils.logger import log_debug, log_info, log_warning

# Price granularity: one price point expected every N seconds
PRICE_GRANULARITY_SECONDS = 5

# Market hours (Pacific Time)
MARKET_OPEN_PT = time(6, 30)
MARKET_CLOSE_PT = time(13, 0)

# Timezone — use PT_TZ from constants.market
PT = PT_TZ


@dataclass
class PriceGap:
    """A gap in price data."""

    start: datetime
    end: datetime
    missing_points: int


@dataclass
class PriceDataResult:
    """Result of fetching historical prices."""

    ticker: str
    date: date
    prices: list[tuple[datetime, float]] = field(default_factory=list)
    expected_count: int = 0
    actual_count: int = 0
    gap_count: int = 0
    gaps: list[PriceGap] = field(default_factory=list)
    source_breakdown: dict[str, int] = field(default_factory=dict)  # {"DB": N}

    @property
    def coverage_pct(self) -> float:
        """Percentage of expected data points we have."""
        if self.expected_count == 0:
            return 0.0
        return round(100 * self.actual_count / self.expected_count, 1)

    @property
    def is_complete(self) -> bool:
        """True if we have all expected data points."""
        return self.gap_count == 0


def _calculate_expected_timestamps(
    target_date: date,
    start_time: time | None = None,
    ticker: str | None = None,
) -> list[datetime]:
    """
    Calculate all expected price timestamps for a trading day.

    Returns timestamps at PRICE_GRANULARITY_SECONDS intervals
    from start_time (or market open) to market close.

    Uses NYSE calendar to determine actual session hours when ticker is
    provided. This handles holidays (returns empty list) and early closes
    (e.g., day after Thanksgiving closes at 10:00 PT instead of 13:00 PT).

    Args:
        target_date: The trading day
        start_time: Optional start time (PT). If provided, only expects prices
                    from this time onward. Used when we know the first trade
                    alert time - no need for prices before the first alert.
        ticker: Optional ticker for calendar-aware session hours. If None,
                falls back to hardcoded MARKET_OPEN_PT / MARKET_CLOSE_PT.
    """
    # Determine market hours: use calendar if ticker provided, else hardcoded
    open_time = MARKET_OPEN_PT
    close_time = MARKET_CLOSE_PT

    if ticker is not None:
        session = get_rth_session(target_date, ticker)
        if session is None:
            return []  # Holiday — no expected coverage
        open_time, close_time = session

    # Create market open/close datetimes in PT
    market_open = PT.localize(datetime.combine(target_date, open_time))
    market_close = PT.localize(datetime.combine(target_date, close_time))

    # Use provided start_time if it's after market open
    if start_time:
        custom_start = PT.localize(datetime.combine(target_date, start_time))
        # Only use custom start if it's within market hours
        if market_open < custom_start < market_close:
            # Round down to nearest bucket boundary (strip microseconds, align to granularity)
            seconds_since_midnight = (
                custom_start.hour * 3600 + custom_start.minute * 60 + custom_start.second
            )
            bucket_seconds = (
                seconds_since_midnight // PRICE_GRANULARITY_SECONDS
            ) * PRICE_GRANULARITY_SECONDS
            bucket_time = time(
                bucket_seconds // 3600,
                (bucket_seconds % 3600) // 60,
                bucket_seconds % 60,
            )
            market_open = PT.localize(datetime.combine(target_date, bucket_time))

    timestamps = []
    current = market_open
    while current < market_close:
        timestamps.append(current)
        current += timedelta(seconds=PRICE_GRANULARITY_SECONDS)

    return timestamps


def _bucket_timestamp(ts: datetime) -> datetime:
    """
    Round a timestamp down to its PRICE_GRANULARITY_SECONDS bucket.

    A price at 06:30:03 covers the 06:30:00 bucket.
    """
    # Ensure timezone aware
    if ts.tzinfo is None:
        ts = pytz.UTC.localize(ts)

    # Convert to PT for bucketing
    ts_pt = ts.astimezone(PT)

    # Round down to nearest granularity bucket
    seconds_since_midnight = ts_pt.hour * 3600 + ts_pt.minute * 60 + ts_pt.second
    bucket_seconds = (
        seconds_since_midnight // PRICE_GRANULARITY_SECONDS
    ) * PRICE_GRANULARITY_SECONDS

    bucket_time = time(
        bucket_seconds // 3600,
        (bucket_seconds % 3600) // 60,
        bucket_seconds % 60,
    )
    bucket_dt = PT.localize(datetime.combine(ts_pt.date(), bucket_time))

    return bucket_dt


def _identify_gaps(
    expected: list[datetime],
    covered: set[datetime],
) -> list[PriceGap]:
    """
    Identify gaps in coverage.

    Returns list of contiguous gap ranges.
    """
    gaps = []
    gap_start = None
    gap_count = 0

    for ts in expected:
        if ts not in covered:
            if gap_start is None:
                gap_start = ts
            gap_count += 1
        else:
            if gap_start is not None:
                # End of a gap
                gap_end = ts - timedelta(seconds=PRICE_GRANULARITY_SECONDS)
                gaps.append(
                    PriceGap(
                        start=gap_start,
                        end=gap_end,
                        missing_points=gap_count,
                    )
                )
                gap_start = None
                gap_count = 0

    # Handle gap at end of day
    if gap_start is not None:
        gaps.append(
            PriceGap(
                start=gap_start,
                end=expected[-1],
                missing_points=gap_count,
            )
        )

    return gaps


async def _fetch_from_db(
    db_pool: "asyncpg.Pool[asyncpg.Record]",
    ticker: str,
    target_date: date,
) -> list[tuple[datetime, float, str]]:
    """
    Fetch prices from database for a ticker and date.

    Returns list of (timestamp, price, source) tuples.
    """
    price_repo = PriceRepository(db_pool)
    return await price_repo.get_prices_for_date_with_source(ticker, target_date)


async def _persist_prices(
    db_pool: "asyncpg.Pool[asyncpg.Record]",
    ticker: str,
    prices: list[tuple[datetime, float]],
    source: str,
) -> int:
    """
    Persist fetched prices to database.

    Returns count of prices inserted.
    """
    if not prices:
        return 0

    # Convert tuples to TypedDicts for repository method
    price_dicts: list[PriceTimestampRow] = [
        PriceTimestampRow(timestamp=ts, price=price) for ts, price in prices
    ]

    price_repo = PriceRepository(db_pool)
    inserted = await price_repo.insert_bulk_prices(ticker, price_dicts, source)

    if inserted > 0:
        log_info(f"Persisted {inserted} {ticker} prices from {source}")

    return inserted


async def get_historical_prices(
    db_pool: "asyncpg.Pool[asyncpg.Record]",
    ticker: str,
    target_date: date,
    start_time: Optional[time] = None,
) -> PriceDataResult:
    """
    Fetch historical prices for a ticker on a specific date.

    Prices must be pre-loaded in DB (via IBKR or Databento).

    Returns prices at PRICE_GRANULARITY_SECONDS intervals from
    start_time (or market open) to close, plus gap analysis.

    Args:
        db_pool: Database connection pool
        ticker: Ticker symbol (e.g., "SPX", "MES")
        target_date: Date to fetch prices for
        start_time: Optional start time (PT). If provided, only expects prices
                    from this time onward. Useful when the first trade alert
                    doesn't occur until later in the day.

    Returns:
        PriceDataResult with prices and gap analysis
    """
    # Calculate expected timestamps (from start_time or market open)
    expected_timestamps = _calculate_expected_timestamps(target_date, start_time, ticker=ticker)
    expected_count = len(expected_timestamps)

    log_debug(f"Expecting {expected_count} price points for {ticker} on {target_date}")

    # Track which buckets are covered and price data
    covered_buckets: dict[datetime, tuple[datetime, float, str]] = {}
    source_counts: dict[str, int] = {"DB": 0}

    # Fetch from DB
    db_prices = await _fetch_from_db(db_pool, ticker, target_date)
    log_debug(f"Found {len(db_prices)} {ticker} prices in DB for {target_date}")

    for ts, price, source in db_prices:
        bucket = _bucket_timestamp(ts)
        # Only count if within market hours
        if bucket in set(expected_timestamps):
            if bucket not in covered_buckets:
                covered_buckets[bucket] = (ts, price, source)
                source_counts["DB"] += 1

    # Gap analysis
    covered_set = set(covered_buckets.keys())
    gaps = _identify_gaps(expected_timestamps, covered_set)

    # Build sorted price list
    prices = []
    for bucket in sorted(covered_buckets.keys()):
        ts, price, _ = covered_buckets[bucket]
        prices.append((ts, price))

    # Build result
    result = PriceDataResult(
        ticker=ticker,
        date=target_date,
        prices=prices,
        expected_count=expected_count,
        actual_count=len(covered_buckets),
        gap_count=sum(g.missing_points for g in gaps),
        gaps=gaps,
        source_breakdown=source_counts,
    )

    # Log summary
    if result.is_complete:
        log_info(
            f"{ticker} price data complete for {target_date}: "
            f"{result.actual_count}/{result.expected_count} points"
        )
    else:
        log_warning(
            f"{ticker} price data incomplete for {target_date}: "
            f"{result.actual_count}/{result.expected_count} points "
            f"({result.gap_count} missing, {len(result.gaps)} gaps)"
        )

    return result


async def check_price_availability(
    db_pool: "asyncpg.Pool[asyncpg.Record]",
    ticker: str,
    target_date: date,
) -> PriceDataResult:
    """
    Check price data availability WITHOUT fetching from external sources.

    Use this for quick availability checks. Use get_historical_prices()
    when you actually need the data and want to fill gaps.
    """
    # Calculate expected timestamps
    expected_timestamps = _calculate_expected_timestamps(target_date, ticker=ticker)
    expected_count = len(expected_timestamps)

    # Fetch from DB only
    db_prices = await _fetch_from_db(db_pool, ticker, target_date)

    # Track coverage
    covered_buckets: set[datetime] = set()
    for ts, _price, _source in db_prices:
        bucket = _bucket_timestamp(ts)
        if bucket in set(expected_timestamps):
            covered_buckets.add(bucket)

    # Gap analysis
    gaps = _identify_gaps(expected_timestamps, covered_buckets)

    return PriceDataResult(
        ticker=ticker,
        date=target_date,
        prices=[],  # Don't return prices for availability check
        expected_count=expected_count,
        actual_count=len(covered_buckets),
        gap_count=sum(g.missing_points for g in gaps),
        gaps=gaps,
        source_breakdown={"DB": len(covered_buckets)},
    )
