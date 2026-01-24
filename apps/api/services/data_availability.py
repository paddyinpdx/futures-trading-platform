"""
Data Availability Service

Validates that all required data exists before running a backtest.
Extracts ticker dependencies from trading profiles and checks availability.

This service attempts to FILL gaps via ThetaData, not just report them.
The final report reflects "best effort" - what's achievable after backfill attempts.

Usage:
    result = await check_backtest_requirements(
        db_pool, profile_name, profile_settings, date_range,
        on_progress=lambda msg, pct: print(f"{pct}%: {msg}")
    )
    if not result.can_proceed:
        print(result.summary)  # Shows what's missing after best effort
"""

from dataclasses import dataclass, field
from datetime import date, time
from enum import Enum
from typing import Callable

import pytz

from repositories.alerts import AlertRepository
from schemas.trading_profiles import ProfileSettings
from services.historical_prices import get_historical_prices
from utils.logger import log_debug, log_info, log_warning

# Time estimate for backfilling one day of price data (seconds)
# ThetaData API typically takes 2-5 seconds per day
BACKFILL_SECONDS_PER_DAY = 3

# Mapping from alert type field names to trade alert source codes
ALERT_TYPE_TO_SOURCE = {
    "reversals": "REV",
    "death_cross": "MAC",
    "golden_cross": "MAC",
    "orb": "ORB",
}

# Progress callback type: (message: str, percent_complete: int) -> None
ProgressCallback = Callable[[str, int], None]


class DataType(str, Enum):
    """Types of data that can be required."""

    PRICES = "prices"
    LEVELS = "levels"
    ZONES = "zones"
    TRADE_ALERTS = "trade_alerts"


class AvailabilityStatus(str, Enum):
    """Status of data availability."""

    OK = "ok"  # All expected data present
    PARTIAL = "partial"  # Some data present but gaps exist
    MISSING = "missing"  # No data found


class Priority:
    """Priority levels for data requirements (lower = more critical)."""

    TRADE_ALERTS = 0  # Must have trade alerts to backtest
    RESTRICTIONS = 1  # Gate whether trade can happen
    POSITION = 2  # Core price data for the traded instrument
    EXIT_CONDITIONS = 3  # Exit logic (includes EMA exit)

    @staticmethod
    def label(priority: int) -> str:
        return {
            0: "Trade Alerts",
            1: "Restrictions",
            2: "Position",
            3: "Exit Conditions",
        }.get(priority, "Other")


@dataclass
class DataRequirement:
    """A single data requirement extracted from a profile."""

    data_type: DataType
    ticker: str
    name: str | None = None  # For levels: "5m8EMA", etc.
    source: str = ""  # Where this requirement came from (for debugging)
    priority: int = Priority.EXIT_CONDITIONS  # Default to lowest priority

    def __hash__(self):
        return hash((self.data_type, self.ticker, self.name))

    def __eq__(self, other):
        if not isinstance(other, DataRequirement):
            return False
        return (
            self.data_type == other.data_type
            and self.ticker == other.ticker
            and self.name == other.name
        )


@dataclass
class AvailabilityResult:
    """Result of checking availability for a single requirement."""

    requirement: DataRequirement
    status: AvailabilityStatus
    available: int = 0
    expected: int = 0
    missing: int = 0
    coverage_pct: float = 0.0
    details: str = ""  # Human-readable details


@dataclass
class BacktestAvailabilityReport:
    """Complete availability report for a backtest."""

    profile_name: str
    date_range: tuple[date, date]
    results: list[AvailabilityResult] = field(default_factory=list)

    @property
    def can_proceed(self) -> bool:
        """True if enough data exists to run the backtest."""
        # Must have trade alerts
        alert_results = [
            r for r in self.results if r.requirement.data_type == DataType.TRADE_ALERTS
        ]
        if not alert_results:
            return False
        for r in alert_results:
            if r.status == AvailabilityStatus.MISSING:
                return False

        # Must have at least partial price data
        price_results = [r for r in self.results if r.requirement.data_type == DataType.PRICES]
        if not price_results:
            return False

        # All price requirements must be at least partial
        for r in price_results:
            if r.status == AvailabilityStatus.MISSING:
                return False

        return True

    @property
    def has_gaps(self) -> bool:
        """True if any requirement has gaps."""
        return any(r.status == AvailabilityStatus.PARTIAL for r in self.results)

    @property
    def summary(self) -> str:
        """Human-readable summary of availability, grouped by priority."""
        lines = [
            f"Data Availability Report: {self.profile_name}",
            f"Date range: {self.date_range[0]} to {self.date_range[1]}",
            "",
        ]

        # Group by priority, then by status within each priority
        for priority in [
            Priority.TRADE_ALERTS,
            Priority.RESTRICTIONS,
            Priority.POSITION,
            Priority.EXIT_CONDITIONS,
        ]:
            priority_results = [r for r in self.results if r.requirement.priority == priority]
            if not priority_results:
                continue

            lines.append(f"=== {Priority.label(priority)} ===")

            for r in priority_results:
                name = f" ({r.requirement.name})" if r.requirement.name else ""
                ticker_info = f"{r.requirement.data_type.value}: {r.requirement.ticker}{name}"

                if r.status == AvailabilityStatus.OK:
                    lines.append(f"  [OK] {ticker_info}")
                elif r.status == AvailabilityStatus.PARTIAL:
                    lines.append(
                        f"  [PARTIAL] {ticker_info} - "
                        f"{r.coverage_pct:.1f}% coverage, {r.missing} missing"
                    )
                else:
                    lines.append(f"  [MISSING] {ticker_info}")

            lines.append("")

        # Final status with appropriate messaging
        if self.can_proceed:
            if self.has_gaps:
                lines.append("Status: CAN PROCEED (with gaps)")
                lines.append("")
                lines.append(
                    "Note: Some data gaps remain after backfill attempts. "
                    "Backtest will run but results may be incomplete."
                )
            else:
                lines.append("Status: READY")
        else:
            lines.append("Status: CANNOT PROCEED")
            lines.append("")
            lines.append(
                "Womp womp. Unable to obtain required price data for this backtest. "
                "ThetaData may not have historical data for the requested ticker/dates, "
                "or the service may be unavailable."
            )
            # Show which tickers are missing
            missing = [
                r
                for r in self.results
                if r.status == AvailabilityStatus.MISSING
                and r.requirement.data_type == DataType.PRICES
            ]
            if missing:
                lines.append("")
                lines.append("Missing price data for:")
                for r in missing:
                    lines.append(f"  - {r.requirement.ticker}")

        return "\n".join(lines)


def extract_requirements_from_profile(
    profile_settings: ProfileSettings | dict,
) -> list[DataRequirement]:
    """
    Extract all data requirements from a trading profile.

    Requirements are extracted in priority order:
    0. Trade alerts - must have alerts to backtest
    1. Restrictions - gate whether a trade can execute
    2. Position ticker - core price data
    3. Exit conditions + EMA exit - trade management

    Args:
        profile_settings: ProfileSettings model or raw dict (for backward compatibility)

    Returns:
        List of DataRequirement objects (deduplicated, priority-ordered)
    """
    # Use dict to dedupe while preserving priority order
    requirements: dict[tuple, DataRequirement] = {}

    # Handle both typed ProfileSettings and legacy dicts
    if isinstance(profile_settings, ProfileSettings):
        position_ticker = profile_settings.position.ticker
        restrictions = profile_settings.management.restrictions
        exit_settings = profile_settings.management.exit_settings
        # Legacy fields don't exist in typed model
        legacy_ema_settings = None
    else:
        position = profile_settings.get("position", {})
        position_ticker = position.get("ticker", "MES1")
        management = profile_settings.get("management", {})
        restrictions = management.get("restrictions", [])
        exit_settings = management.get("exit_settings", {})
        legacy_ema_settings = management.get("exit_on_loss_of_ema", {})

    # --- Priority 0: Trade alerts (most critical - can't backtest without alerts) ---
    req = DataRequirement(
        data_type=DataType.TRADE_ALERTS,
        ticker=position_ticker,
        source="position.ticker",
        priority=Priority.TRADE_ALERTS,
    )
    requirements[(req.data_type, req.ticker, req.name)] = req

    # --- Priority 1: Restrictions (gates trade execution) ---
    for i, restriction in enumerate(restrictions):
        # Handle both typed RestrictionCriterion and legacy dicts
        if isinstance(profile_settings, ProfileSettings):
            restriction_type = restriction.type
            ticker = restriction.ticker
        else:
            restriction_type = restriction.get("type")
            ticker = restriction.get("ticker")

        if restriction_type == "price" and ticker:
            req = DataRequirement(
                data_type=DataType.PRICES,
                ticker=ticker,
                source=f"restrictions[{i}]",
                priority=Priority.RESTRICTIONS,
            )
            requirements[(req.data_type, req.ticker, req.name)] = req

    # --- Priority 2: Position ticker (core price data) ---
    req = DataRequirement(
        data_type=DataType.PRICES,
        ticker=position_ticker,
        source="position.ticker",
        priority=Priority.POSITION,
    )
    requirements[(req.data_type, req.ticker, req.name)] = req

    # --- Priority 3: Exit conditions + EMA exit (trade management) ---
    if exit_settings:
        # Convert to dict for _extract_from_exit_settings (handles both typed and dict)
        if isinstance(profile_settings, ProfileSettings):
            exit_dict = exit_settings.model_dump()
        else:
            exit_dict = exit_settings
        _extract_from_exit_settings(
            exit_dict, requirements, "exit_settings", default_ticker=position_ticker
        )

    # Legacy: long/short exit settings (only in dict format)
    if not isinstance(profile_settings, ProfileSettings):
        management = profile_settings.get("management", {})
        for exit_key in ["long_exit_settings", "short_exit_settings"]:
            legacy_exit = management.get(exit_key, {})
            if legacy_exit:
                _extract_from_exit_settings(
                    legacy_exit, requirements, exit_key, default_ticker=position_ticker
                )

    # Legacy EMA exit (only in dict format)
    if legacy_ema_settings:
        ema_period = legacy_ema_settings.get("ema")
        if ema_period:
            req = DataRequirement(
                data_type=DataType.LEVELS,
                ticker=position_ticker,
                name=f"5m{ema_period}EMA",
                source="exit_on_loss_of_ema",
                priority=Priority.EXIT_CONDITIONS,
            )
            requirements[(req.data_type, req.ticker, req.name)] = req

    return list(requirements.values())


def _extract_from_exit_settings(
    exit_settings: dict,
    requirements: dict[tuple, DataRequirement],
    source_prefix: str,
    default_ticker: str = "MES1",
) -> None:
    """
    Extract requirements from an ExitSettings object.

    If watch_ticker is not specified in a condition, defaults to the position ticker.
    This ensures all exit conditions are checked even without explicit ticker config.
    """
    for condition_key in ["take_profit", "stop_loss", "breakeven_trigger"]:
        condition = exit_settings.get(condition_key)
        if not condition:
            continue

        # Default to position ticker if watch_ticker not specified
        watch_ticker = condition.get("watch_ticker") or default_ticker

        source = f"{source_prefix}.{condition_key}"

        # Level-based condition
        level_name = condition.get("level_name")
        if level_name:
            req = DataRequirement(
                data_type=DataType.LEVELS,
                ticker=watch_ticker,
                name=level_name,
                source=source,
                priority=Priority.EXIT_CONDITIONS,
            )
            requirements[(req.data_type, req.ticker, req.name)] = req

        # Zone-based condition
        zone_type = condition.get("zone_type")
        if zone_type:
            req = DataRequirement(
                data_type=DataType.ZONES,
                ticker=watch_ticker,
                source=source,
                priority=Priority.EXIT_CONDITIONS,
            )
            requirements[(req.data_type, req.ticker, req.name)] = req

        # Static price or points-from-entry need price data
        if condition.get("static_price") or condition.get("points_from_entry"):
            req = DataRequirement(
                data_type=DataType.PRICES,
                ticker=watch_ticker,
                source=source,
                priority=Priority.EXIT_CONDITIONS,
            )
            requirements[(req.data_type, req.ticker, req.name)] = req


def _count_trading_days(start_date: date, end_date: date) -> int:
    """Count weekdays in a date range (simple, excludes holidays)."""
    from datetime import timedelta

    count = 0
    current = start_date
    while current <= end_date:
        if current.weekday() < 5:
            count += 1
        current = current + timedelta(days=1)
    return count


def estimate_backfill_time(start_date: date, end_date: date) -> int:
    """Estimate seconds needed to backfill price data for a date range."""
    trading_days = _count_trading_days(start_date, end_date)
    return trading_days * BACKFILL_SECONDS_PER_DAY


async def _get_first_alert_times(
    db_pool,
    start_date: date,
    end_date: date,
    usable_alert_pairs: set[tuple[str, str]],
) -> dict[date, time]:
    """
    Get the time of the first usable trade alert for each day in the range.

    Used to optimize price data checking - we only need prices from the first
    alert onward, not from market open.

    Args:
        db_pool: Database connection pool
        start_date: Start of date range
        end_date: End of date range
        usable_alert_pairs: Set of (source, ticker) pairs that are usable

    Returns:
        Dict mapping dates to the time (PT) of the first alert on that day.
        Days with no alerts are not included in the dict.
    """

    if not usable_alert_pairs:
        return {}

    # Build WHERE clause for usable pairs
    pair_conditions = " OR ".join(
        f"(source = '{source}' AND ticker = '{ticker}')" for source, ticker in usable_alert_pairs
    )

    query = f"""
        SELECT
            DATE(created_at AT TIME ZONE 'America/Los_Angeles') as alert_date,
            MIN(created_at AT TIME ZONE 'America/Los_Angeles') as first_alert_time
        FROM trade_alerts
        WHERE DATE(created_at AT TIME ZONE 'America/Los_Angeles') >= $1
          AND DATE(created_at AT TIME ZONE 'America/Los_Angeles') <= $2
          AND ({pair_conditions})
        GROUP BY DATE(created_at AT TIME ZONE 'America/Los_Angeles')
    """

    rows = await db_pool.fetch(query, start_date, end_date)

    result = {}
    for row in rows:
        alert_date = row["alert_date"]
        first_alert_dt = row["first_alert_time"]
        if first_alert_dt:
            # Extract just the time component
            result[alert_date] = first_alert_dt.time()

    return result


async def _fetch_and_backfill_prices_for_range(
    db_pool,
    ticker: str,
    start_date: date,
    end_date: date,
    on_progress: ProgressCallback | None = None,
    first_alert_times: dict[date, time] | None = None,
) -> AvailabilityResult:
    """
    Fetch prices for a date range, attempting to backfill gaps via ThetaData.

    Uses get_historical_prices() which tries DB first, then ThetaData,
    and persists any new data for future use.

    Args:
        db_pool: Database connection pool
        ticker: Ticker to fetch prices for
        start_date: Start of date range
        end_date: End of date range
        on_progress: Optional progress callback
        first_alert_times: Optional dict mapping dates to the time of the first
                          trade alert on that day. If provided, only expects
                          prices from that time onward (not from market open).
    """
    from datetime import timedelta

    total_expected = 0
    total_actual = 0
    total_gaps = 0
    days_checked = 0

    # Count total trading days for progress
    total_trading_days = _count_trading_days(start_date, end_date)

    current = start_date
    while current <= end_date:
        # Skip weekends
        if current.weekday() < 5:
            days_checked += 1

            # Report progress
            if on_progress:
                pct = int(100 * days_checked / total_trading_days) if total_trading_days > 0 else 0
                on_progress(
                    f"Fetching {ticker} prices for {current} ({days_checked}/{total_trading_days})",
                    pct,
                )

            # Get the first alert time for this day (if known)
            day_start_time = first_alert_times.get(current) if first_alert_times else None

            # This attempts DB -> ThetaData fallback and persists results
            result = await get_historical_prices(db_pool, ticker, current, day_start_time)
            total_expected += result.expected_count
            total_actual += result.actual_count
            total_gaps += result.gap_count

        current = current + timedelta(days=1)

    coverage_pct = (100 * total_actual / total_expected) if total_expected > 0 else 0.0

    if total_actual == 0:
        status = AvailabilityStatus.MISSING
    elif total_gaps == 0:
        status = AvailabilityStatus.OK
    else:
        status = AvailabilityStatus.PARTIAL

    return AvailabilityResult(
        requirement=DataRequirement(
            data_type=DataType.PRICES,
            ticker=ticker,
            source="",
        ),
        status=status,
        available=total_actual,
        expected=total_expected,
        missing=total_gaps,
        coverage_pct=round(coverage_pct, 1),
        details=f"{total_actual}/{total_expected} price points",
    )


async def _check_level_availability(
    db_pool,
    ticker: str,
    level_name: str,
    start_date: date,
    end_date: date,
) -> AvailabilityResult:
    """Check if a specific level exists for the date range."""
    # Query for level data in the date range
    count = await db_pool.fetchval(
        """
        SELECT COUNT(DISTINCT DATE(created_at AT TIME ZONE 'America/Los_Angeles'))
        FROM levels
        WHERE ticker = $1
          AND name = $2
          AND DATE(created_at AT TIME ZONE 'America/Los_Angeles') >= $3
          AND DATE(created_at AT TIME ZONE 'America/Los_Angeles') <= $4
        """,
        ticker,
        level_name,
        start_date,
        end_date,
    )

    # Count expected trading days (simple - excludes weekends)
    from datetime import timedelta

    expected_days = 0
    current = start_date
    while current <= end_date:
        if current.weekday() < 5:
            expected_days += 1
        current = current + timedelta(days=1)

    if count == 0:
        status = AvailabilityStatus.MISSING
    elif count >= expected_days:
        status = AvailabilityStatus.OK
    else:
        status = AvailabilityStatus.PARTIAL

    return AvailabilityResult(
        requirement=DataRequirement(
            data_type=DataType.LEVELS,
            ticker=ticker,
            name=level_name,
            source="",
        ),
        status=status,
        available=count,
        expected=expected_days,
        missing=expected_days - count,
        coverage_pct=round(100 * count / expected_days, 1) if expected_days > 0 else 0.0,
        details=f"Found {count}/{expected_days} days with level data",
    )


async def _check_zone_availability(
    db_pool,
    ticker: str,
    start_date: date,
    end_date: date,
) -> AvailabilityResult:
    """Check if zones exist for the date range."""
    count = await db_pool.fetchval(
        """
        SELECT COUNT(*)
        FROM zones
        WHERE ticker = $1
          AND DATE(created_at AT TIME ZONE 'America/Los_Angeles') >= $2
          AND DATE(created_at AT TIME ZONE 'America/Los_Angeles') <= $3
          AND invalidated_at IS NULL
        """,
        ticker,
        start_date,
        end_date,
    )

    # Zones don't have a strict "expected" count, so we just check if any exist
    if count == 0:
        status = AvailabilityStatus.MISSING
    else:
        status = AvailabilityStatus.OK

    return AvailabilityResult(
        requirement=DataRequirement(
            data_type=DataType.ZONES,
            ticker=ticker,
            source="",
        ),
        status=status,
        available=count,
        expected=0,  # No expected count for zones
        missing=0,
        coverage_pct=100.0 if count > 0 else 0.0,
        details=f"Found {count} active zones",
    )


def _build_usable_alert_pairs(
    profile_settings: ProfileSettings | dict, position_ticker: str
) -> set[tuple[str, str]]:
    """Build set of (source, ticker) pairs that are usable based on profile config.

    Args:
        profile_settings: ProfileSettings model or raw dict (for backward compatibility)
        position_ticker: Default ticker when trade_alert_ticker is not set

    Returns:
        Set of (source, ticker) tuples representing usable alert combinations
    """
    usable_pairs: set[tuple[str, str]] = set()

    # Handle both typed ProfileSettings and legacy dicts
    if isinstance(profile_settings, ProfileSettings):
        alert_types = profile_settings.qualification.alert_types
        # Access typed AlertTypeConfig objects
        for alert_type_name, source_code in ALERT_TYPE_TO_SOURCE.items():
            config = getattr(alert_types, alert_type_name, None)
            if config is None:
                enabled = alert_type_name != "orb"
                ticker = position_ticker
            else:
                enabled = config.enabled
                ticker = config.trade_alert_ticker or position_ticker
            if enabled:
                usable_pairs.add((source_code, ticker))
    else:
        # Legacy dict path (for callers not yet migrated)
        qualification = profile_settings.get("qualification", {})
        alert_types = qualification.get("alert_types", {})
        for alert_type_name, source_code in ALERT_TYPE_TO_SOURCE.items():
            config = alert_types.get(alert_type_name)
            if config is None:
                enabled = alert_type_name != "orb"
                ticker = position_ticker
            elif isinstance(config, bool):
                enabled = config
                ticker = position_ticker
            else:
                enabled = config.get("enabled", True)
                ticker = config.get("trade_alert_ticker") or position_ticker
            if enabled:
                usable_pairs.add((source_code, ticker))

    return usable_pairs


async def _check_trade_alerts_availability(
    db_pool,
    ticker: str,
    start_date: date,
    end_date: date,
    usable_pairs: set[tuple[str, str]] | None = None,
) -> AvailabilityResult:
    """Check if trade alerts exist for the ticker in the date range.

    Trade alerts are required for backtesting - without them, there's nothing to test.
    Shows all discovered alerts grouped by ticker+source with usability based on
    the profile's alert type configuration.

    Args:
        db_pool: Database connection pool
        ticker: Position ticker (used for display and fallback)
        start_date: Start date for alert search
        end_date: End date for alert search
        usable_pairs: Set of (source, ticker) pairs that are usable. If None,
            falls back to simple ticker matching.
    """
    # Get all trade alerts in the date range, grouped by ticker and source
    all_alerts = await db_pool.fetch(
        """
        SELECT ticker, source, COUNT(*) as count
        FROM trade_alerts
        WHERE DATE(created_at AT TIME ZONE 'America/Los_Angeles') >= $1
          AND DATE(created_at AT TIME ZONE 'America/Los_Angeles') <= $2
          AND direction IS NOT NULL
        GROUP BY ticker, source
        ORDER BY ticker, source
        """,
        start_date,
        end_date,
    )

    # Count usable alerts based on profile config
    if usable_pairs:
        matching_alerts = sum(
            row["count"] for row in all_alerts if (row["source"], row["ticker"]) in usable_pairs
        )
    else:
        # Fallback: simple ticker matching
        matching_alerts = sum(row["count"] for row in all_alerts if row["ticker"] == ticker)
    total_alerts = sum(row["count"] for row in all_alerts)

    # Count days with at least one usable alert (for coverage calculation)
    if usable_pairs:
        # Build WHERE clause for usable pairs
        pair_conditions = " OR ".join(
            f"(source = '{src}' AND ticker = '{tkr}')" for src, tkr in usable_pairs
        )
        if pair_conditions:
            days_with_alerts = await db_pool.fetchval(
                f"""
                SELECT COUNT(DISTINCT DATE(created_at AT TIME ZONE 'America/Los_Angeles'))
                FROM trade_alerts
                WHERE DATE(created_at AT TIME ZONE 'America/Los_Angeles') >= $1
                  AND DATE(created_at AT TIME ZONE 'America/Los_Angeles') <= $2
                  AND direction IS NOT NULL
                  AND ({pair_conditions})
                """,
                start_date,
                end_date,
            )
        else:
            days_with_alerts = 0
    else:
        days_with_alerts = await db_pool.fetchval(
            """
            SELECT COUNT(DISTINCT DATE(created_at AT TIME ZONE 'America/Los_Angeles'))
            FROM trade_alerts
            WHERE ticker = $1
              AND DATE(created_at AT TIME ZONE 'America/Los_Angeles') >= $2
              AND DATE(created_at AT TIME ZONE 'America/Los_Angeles') <= $3
              AND direction IS NOT NULL
            """,
            ticker,
            start_date,
            end_date,
        )

    # Build details breakdown: each ticker+source with usability indicator
    # Format: [check/block] [ticker] [qty] [source]
    detail_lines = []
    for row in all_alerts:
        if usable_pairs:
            is_usable = (row["source"], row["ticker"]) in usable_pairs
        else:
            is_usable = row["ticker"] == ticker
        indicator = "\u2713" if is_usable else "\u2717"  # check mark or X
        qty = row["count"]
        detail_lines.append(f"{indicator} {row['ticker']}: {qty} {row['source']}")

    # Count expected trading days
    expected_days = _count_trading_days(start_date, end_date)

    if days_with_alerts == 0:
        status = AvailabilityStatus.MISSING
    elif days_with_alerts >= expected_days:
        status = AvailabilityStatus.OK
    else:
        status = AvailabilityStatus.PARTIAL

    coverage = (days_with_alerts / expected_days * 100) if expected_days > 0 else 0.0

    # Summary line + breakdown
    if total_alerts == 0:
        details = "No trade alerts found"
    elif detail_lines:
        summary = f"{matching_alerts} usable of {total_alerts} total"
        details = f"{summary}\n" + "\n".join(detail_lines)
    else:
        details = f"{matching_alerts} trade alert{'s' if matching_alerts != 1 else ''}"

    return AvailabilityResult(
        requirement=DataRequirement(
            data_type=DataType.TRADE_ALERTS,
            ticker=ticker,
            source="",
        ),
        status=status,
        available=matching_alerts,  # Usable alert count
        expected=expected_days,  # Expected trading days
        missing=max(0, expected_days - days_with_alerts),
        coverage_pct=coverage,
        details=details,
    )


async def check_backtest_requirements(
    db_pool,
    profile_name: str,
    profile_settings: dict,
    date_range: tuple[date, date],
    on_progress: ProgressCallback | None = None,
) -> BacktestAvailabilityReport:
    """
    Check data availability for a backtest, attempting to fill gaps.

    This function actively tries to backfill missing price data via ThetaData.
    The final report reflects the "best effort" state after all backfill attempts.

    Args:
        db_pool: Database connection pool
        profile_name: Name of the trading profile
        profile_settings: The 'settings' dict from the profile
        date_range: (start_date, end_date) tuple
        on_progress: Optional callback for progress updates (message, percent)

    Returns:
        BacktestAvailabilityReport with detailed results after backfill attempts
    """
    start_date, end_date = date_range

    log_info(f"Checking data availability for {profile_name}: {start_date} to {end_date}")

    # Extract all requirements from the profile
    requirements = extract_requirements_from_profile(profile_settings)
    log_debug(f"Found {len(requirements)} data requirements")

    # Build usable alert pairs from profile config for trade alert checking
    position = profile_settings.get("position", {})
    position_ticker = position.get("ticker", "MES1")
    usable_alert_pairs = _build_usable_alert_pairs(profile_settings, position_ticker)
    log_debug(f"Usable alert pairs: {usable_alert_pairs}")

    # Get first alert time for each day - we only need prices from then onward
    first_alert_times = await _get_first_alert_times(
        db_pool, start_date, end_date, usable_alert_pairs
    )
    if first_alert_times:
        log_debug(f"First alert times: {first_alert_times}")

    # Count price requirements for time estimation
    price_reqs = [r for r in requirements if r.data_type == DataType.PRICES]
    trading_days = _count_trading_days(start_date, end_date)
    total_price_days = len(price_reqs) * trading_days

    if on_progress and total_price_days > 0:
        est_seconds = total_price_days * BACKFILL_SECONDS_PER_DAY
        on_progress(
            f"Checking {len(requirements)} requirements, ~{est_seconds}s for price backfill",
            0,
        )

    # Check each requirement
    results: list[AvailabilityResult] = []
    price_days_processed = 0

    for req in requirements:
        log_debug(f"Checking {req.data_type.value}: {req.ticker} ({req.name or 'all'})")

        if req.data_type == DataType.PRICES:
            # Use the backfill version with per-day progress
            # Create progress callback that captures current state
            def make_price_progress(processed_so_far: int) -> ProgressCallback:
                def price_progress(msg: str, day_pct: int) -> None:
                    if on_progress and total_price_days > 0:
                        overall_pct = int(
                            100
                            * (processed_so_far + (day_pct / 100 * trading_days))
                            / total_price_days
                        )
                        on_progress(msg, min(overall_pct, 99))

                return price_progress

            result = await _fetch_and_backfill_prices_for_range(
                db_pool,
                req.ticker,
                start_date,
                end_date,
                on_progress=make_price_progress(price_days_processed) if on_progress else None,
                first_alert_times=first_alert_times,
            )
            result.requirement = req
            price_days_processed += trading_days

        elif req.data_type == DataType.LEVELS:
            result = await _check_level_availability(
                db_pool, req.ticker, req.name, start_date, end_date
            )
            result.requirement = req

        elif req.data_type == DataType.ZONES:
            result = await _check_zone_availability(db_pool, req.ticker, start_date, end_date)
            result.requirement = req

        elif req.data_type == DataType.TRADE_ALERTS:
            result = await _check_trade_alerts_availability(
                db_pool, req.ticker, start_date, end_date, usable_alert_pairs
            )
            result.requirement = req

        else:
            log_warning(f"Unknown data type: {req.data_type}")
            continue

        results.append(result)
        log_debug(f"  -> {result.status.value}: {result.available}/{result.expected}")

    report = BacktestAvailabilityReport(
        profile_name=profile_name,
        date_range=date_range,
        results=results,
    )

    # Final progress update
    if on_progress:
        if report.can_proceed:
            on_progress("Data availability check complete", 100)
        else:
            on_progress("Data availability check complete - missing required data", 100)

    log_info(f"Availability check complete: can_proceed={report.can_proceed}")

    return report


async def get_backtest_trade_alerts(
    db_pool,
    profile_settings: dict,
    backtest_date: date,
    tz: pytz.BaseTzInfo,
) -> list[dict]:
    """
    Get all trade alerts for backtesting on a given date.

    Note: This no longer filters by (source, ticker) pairs. That filtering is now
    handled by TradeAlertProcessingService, which is the single source of truth
    for alert eligibility. The backtester loads all alerts and lets the trade
    manager decide which are tradeable.

    Args:
        db_pool: Database connection pool
        profile_settings: The 'settings' dict from a TradingProfile (kept for API compat)
        backtest_date: The date to load alerts for
        tz: Timezone for date comparison

    Returns:
        List of trade alert dicts with stored confidence if available
    """
    # Fetch all alerts for the date - filtering happens in trade manager
    alert_repo = AlertRepository(db_pool)
    return await alert_repo.get_trade_alerts_for_backtest(
        backtest_date=backtest_date,
        tz=tz,
    )
