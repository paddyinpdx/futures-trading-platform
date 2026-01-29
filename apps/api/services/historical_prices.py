"""
Historical Price Service

Single-responsibility module for fetching historical prices.
Used by backtester and data availability checker.

Fallback chain: DB → ThetaData
No implicit ticker mapping - caller specifies exactly what ticker it wants.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Optional

import pytz

from domain.types import PriceTimestampRow
from repositories.prices import PriceRepository

if TYPE_CHECKING:
    import asyncpg
from utils.logger import log_debug, log_info, log_warning

# Price granularity: one price point expected every N seconds
PRICE_GRANULARITY_SECONDS = 5

# Market hours (Pacific Time)
MARKET_OPEN_PT = time(6, 30)
MARKET_CLOSE_PT = time(13, 0)

# Timezone
PT = pytz.timezone("America/Los_Angeles")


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
    source_breakdown: dict[str, int] = field(default_factory=dict)  # {"DB": N, "THETADATA": M}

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
) -> list[datetime]:
    """
    Calculate all expected price timestamps for a trading day.

    Returns timestamps at PRICE_GRANULARITY_SECONDS intervals
    from start_time (or market open) to market close.

    Args:
        target_date: The trading day
        start_time: Optional start time (PT). If provided, only expects prices
                    from this time onward. Used when we know the first trade
                    alert time - no need for prices before the first alert.
    """
    # Create market open/close datetimes in PT
    market_open = PT.localize(datetime.combine(target_date, MARKET_OPEN_PT))
    market_close = PT.localize(datetime.combine(target_date, MARKET_CLOSE_PT))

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


async def _fetch_from_thetadata(
    ticker: str,
    target_date: date,
) -> list[tuple[datetime, float]]:
    """
    Fetch prices from ThetaData for a ticker and date.

    Returns list of (timestamp, price) tuples.
    """
    try:
        from brokers.thetadata.client import get_theta_client

        theta_client = get_theta_client()

        if not await theta_client.health_check():
            log_warning("ThetaData terminal not available")
            return []

        log_info(f"Fetching {ticker} prices for {target_date} from ThetaData...")

        # Request at our granularity
        price_data = await theta_client.get_historical_index_prices(
            ticker=ticker,
            target_date=target_date,
            interval_ms=PRICE_GRANULARITY_SECONDS * 1000,
        )

        return [(p["timestamp"], p["price"]) for p in price_data]

    except Exception as e:  # noqa: BLE001 - external ThetaData API failure
        log_warning(f"ThetaData fetch failed for {ticker}: {e}")
        return []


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

    Fallback chain: DB → ThetaData

    Returns prices at PRICE_GRANULARITY_SECONDS intervals from
    start_time (or market open) to close, plus gap analysis.

    Args:
        db_pool: Database connection pool
        ticker: Ticker symbol (e.g., "SPX", "MES1")
        target_date: Date to fetch prices for
        start_time: Optional start time (PT). If provided, only expects prices
                    from this time onward. Useful when the first trade alert
                    doesn't occur until later in the day.

    Returns:
        PriceDataResult with prices and gap analysis
    """
    # Calculate expected timestamps (from start_time or market open)
    expected_timestamps = _calculate_expected_timestamps(target_date, start_time)
    expected_count = len(expected_timestamps)

    log_debug(f"Expecting {expected_count} price points for {ticker} on {target_date}")

    # Track which buckets are covered and price data
    covered_buckets: dict[datetime, tuple[datetime, float, str]] = {}
    source_counts = {"DB": 0, "THETADATA": 0}

    # Step 1: Fetch from DB
    db_prices = await _fetch_from_db(db_pool, ticker, target_date)
    log_debug(f"Found {len(db_prices)} {ticker} prices in DB for {target_date}")

    for ts, price, source in db_prices:
        bucket = _bucket_timestamp(ts)
        # Only count if within market hours
        if bucket in set(expected_timestamps):
            if bucket not in covered_buckets:
                covered_buckets[bucket] = (ts, price, source)
                source_counts["DB"] += 1

    # Step 2: Check for gaps
    covered_set = set(covered_buckets.keys())
    initial_gaps = _identify_gaps(expected_timestamps, covered_set)

    # Step 3: If gaps exist, try ThetaData
    if initial_gaps:
        total_missing = sum(g.missing_points for g in initial_gaps)
        log_info(
            f"{ticker} has {len(initial_gaps)} gaps ({total_missing} missing points), "
            f"trying ThetaData..."
        )

        theta_prices = await _fetch_from_thetadata(ticker, target_date)

        if theta_prices:
            # Persist to DB for future use
            await _persist_prices(db_pool, ticker, theta_prices, "THETADATA")

            # Add to covered buckets
            for ts, price in theta_prices:
                bucket = _bucket_timestamp(ts)
                if bucket in set(expected_timestamps) and bucket not in covered_buckets:
                    covered_buckets[bucket] = (ts, price, "THETADATA")
                    source_counts["THETADATA"] += 1

    # Step 4: Final gap analysis
    covered_set = set(covered_buckets.keys())
    final_gaps = _identify_gaps(expected_timestamps, covered_set)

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
        gap_count=sum(g.missing_points for g in final_gaps),
        gaps=final_gaps,
        source_breakdown=source_counts,
    )

    # Log summary
    if result.is_complete:
        log_info(
            f"{ticker} price data complete for {target_date}: "
            f"{result.actual_count}/{result.expected_count} points "
            f"(DB: {source_counts['DB']}, ThetaData: {source_counts['THETADATA']})"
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
    expected_timestamps = _calculate_expected_timestamps(target_date)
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
