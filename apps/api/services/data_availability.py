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
from datetime import date, datetime, time
from enum import Enum
from typing import TYPE_CHECKING, Any, Callable

import pytz

if TYPE_CHECKING:
    import asyncpg

    from schemas.responses import AlertsHealthResponse

from domain.types import TradeAlertForBacktest
from repositories.alerts import AlertRepository
from repositories.conditions import ConditionsRepository
from repositories.levels import LevelRepository
from repositories.zones import ZoneRepository
from schemas.trading_profiles import ProfileSettings
from services.historical_prices import get_historical_prices
from services.trading.qualification_constants import C
from utils.instruments import get_trading_days
from utils.logger import log_debug, log_info, log_warning

if TYPE_CHECKING:
    from repositories import Repositories

# =============================================================================
# Qualification Data Requirements
# =============================================================================
# This section defines what data the trading engine needs for qualification.
# Used by both live health checks and backtest availability checks.
# This is the SINGLE SOURCE OF TRUTH for qualification data requirements.

# Staleness thresholds (minutes) during market hours
STALE_THRESHOLD_CONDITIONS = 10  # Conditions should update every ~5 min
STALE_THRESHOLD_DYNAMIC_LEVELS = 5  # EMAs should update frequently

# Market close time in PT (after this, staleness checks are skipped)
MARKET_CLOSE_PT = time(13, 0)  # 1:00 PM PT

# =============================================================================
# Level Sources and Expected Levels
# =============================================================================
# Levels are organized by source (indicator). Each source has expected levels.
# This allows the UI to show "Levels (KDL)", "Levels (MPL)", "Levels (MA)" separately.

# KDL = Key Daily Levels indicator (static session levels sent once at market open)
LEVELS_BY_SOURCE_KDL = [
    "prior_rth_high",
    "prior_rth_low",
    "settlement",
    "on_high",
    "on_low",
]

# MPL = Market Profile Levels indicator (value area levels)
LEVELS_BY_SOURCE_MPL = [
    "val",
    "vah",
    "poc",
]

# MA = Moving Average indicator (dynamic EMAs updated throughout the day)
LEVELS_BY_SOURCE_MA = [
    "5m8EMA",
    "5m21EMA",
    "D8EMA",
    "D21EMA",
    "D50EMA",
    "D200EMA",
]

# All level sources with their expected levels
# Used by both live health checks and backtest availability
LEVEL_SOURCES = {
    "KDL": LEVELS_BY_SOURCE_KDL,
    "MPL": LEVELS_BY_SOURCE_MPL,
    "MA": LEVELS_BY_SOURCE_MA,
}

# Significant levels for qualification are from these sources
SIGNIFICANT_LEVEL_SOURCES = ["KDL", "MPL"]

# Legacy aliases (for backward compatibility)
EXPECTED_STATIC_LEVELS = LEVELS_BY_SOURCE_KDL + LEVELS_BY_SOURCE_MPL
EXPECTED_DYNAMIC_LEVELS = LEVELS_BY_SOURCE_MA

# Market Conditions fields
CONDITIONS_FIELDS = [
    "volatility_percentile",  # Blocker if too low
    "momentum_state",  # Freight train penalty / deceleration boost
    "opinion_score",  # Prime/developing/weak adjustments
    "overextension",  # Rubber band boost
]
REQUIRED_CONDITIONS = ["volatility_percentile", "momentum_state"]
OPTIONAL_CONDITIONS = ["opinion_score", "overextension"]


# =============================================================================
# Check Result Dataclasses
# =============================================================================


@dataclass
class LevelCheckResult:
    """Result of checking levels for a single source (KDL, MPL, MA) on one day."""

    source: str  # KDL, MPL, MA
    status: str  # "ok", "warning", "error"
    present: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    expected: list[str] = field(default_factory=list)
    # Staleness (only populated for today + market hours)
    stale: list[str] = field(default_factory=list)
    stale_minutes: int | None = None


@dataclass
class ConditionsCheckResult:
    """Result of checking market conditions for one day."""

    status: str  # "ok", "warning", "error"
    has_data: bool
    # Staleness (only populated for today + market hours)
    stale_minutes: int | None = None
    last_updated: str | None = None


@dataclass
class ZonesCheckResult:
    """Result of checking FVG zones for one day."""

    status: str  # "ok" (zones are optional)
    nearby_count: int
    total_count: int
    threshold: int
    price_available: bool = True


@dataclass
class DayCheckResult:
    """Result of checking all data requirements for a single day.

    This is the CORE unit of work. Both live health and backtest availability
    use this - live checks one day, backtest checks N days and aggregates.
    """

    date: date
    ticker: str
    levels: dict[str, LevelCheckResult]  # Keyed by source: KDL, MPL, MA
    conditions: ConditionsCheckResult
    zones: ZonesCheckResult
    # Staleness info (only for today during market hours)
    checked_staleness: bool = False

    @property
    def overall_status(self) -> str:
        """Determine overall status (worst of all checks)."""
        all_statuses = [r.status for r in self.levels.values()]
        all_statuses.append(self.conditions.status)
        all_statuses.append(self.zones.status)

        if "error" in all_statuses:
            return "error"
        if "warning" in all_statuses:
            return "warning"
        return "ok"

    @property
    def has_all_required_data(self) -> bool:
        """True if no errors (warnings are acceptable)."""
        return self.overall_status != "error"


# =============================================================================
# Live and Historical Check Functions
# =============================================================================


def _is_market_hours() -> bool:
    """Check if current time is during market hours (before 1pm PT)."""
    pt = pytz.timezone("America/Los_Angeles")
    now_pt = datetime.now(pt)
    return now_pt.time() < MARKET_CLOSE_PT


async def check_latest(
    repos: "Repositories",
    ticker: str,
    current_price: float | None = None,
) -> DayCheckResult:
    """
    Check the LATEST/CURRENT data for qualification readiness.

    Gets the most recent data and checks staleness if during market hours.
    Used by /alerts/check-qual-data for live monitoring.

    Args:
        repos: Repository collection for database access
        ticker: Position ticker to check
        current_price: Current price for zone proximity filtering (optional)

    Returns:
        DayCheckResult with current data status and staleness info
    """
    today = date.today()
    should_check_staleness = _is_market_hours()

    pt = pytz.timezone("America/Los_Angeles")
    now = datetime.now(pt)

    # Check levels by source - get CURRENT levels
    levels_results: dict[str, LevelCheckResult] = {}
    all_levels = await repos.levels.get_levels_as_dict(ticker)

    for source, expected_levels in LEVEL_SOURCES.items():
        present, missing = _check_levels_presence(all_levels, expected_levels)

        # Check staleness for MA (dynamic) levels only, during market hours
        stale = []
        max_stale_minutes = None
        if should_check_staleness and source == "MA":
            for name in present:
                level_data = all_levels[name]
                if isinstance(level_data, dict) and "created_at" in level_data:
                    created_at = level_data["created_at"]
                    if isinstance(created_at, datetime):
                        age_minutes = (now - created_at.astimezone(now.tzinfo)).total_seconds() / 60
                        if age_minutes > STALE_THRESHOLD_DYNAMIC_LEVELS:
                            stale.append(name)
                            if max_stale_minutes is None or age_minutes > max_stale_minutes:
                                max_stale_minutes = int(age_minutes)

        status = _determine_level_status(len(present), len(expected_levels), len(stale))

        levels_results[source] = LevelCheckResult(
            source=source,
            status=status,
            present=present,
            missing=missing,
            expected=expected_levels,
            stale=stale,
            stale_minutes=max_stale_minutes,
        )

    # Check conditions - get LATEST conditions
    conditions_data = await repos.conditions.get_latest(ticker)
    has_conditions = conditions_data is not None

    stale_minutes = None
    last_updated = None
    if has_conditions and should_check_staleness and conditions_data is not None:
        conditions_created_at: datetime | None = conditions_data.get("created_at")
        if isinstance(conditions_created_at, datetime):
            stale_minutes = int(
                (now - conditions_created_at.astimezone(now.tzinfo)).total_seconds() / 60
            )
            last_updated = conditions_created_at.isoformat()

    conditions_status = _determine_conditions_status(
        has_conditions,
        stale_minutes if should_check_staleness else None,
        STALE_THRESHOLD_CONDITIONS,
    )

    conditions_result = ConditionsCheckResult(
        status=conditions_status,
        has_data=has_conditions,
        stale_minutes=stale_minutes if should_check_staleness else None,
        last_updated=last_updated,
    )

    # Check zones - get CURRENT active zones
    zones = await repos.zones.get_current_zones(ticker)
    max_distance = C.PROXIMITY_MAX_DISTANCE

    _, nearby_count, total_count = filter_zones_by_proximity(zones, current_price, max_distance)

    zones_result = ZonesCheckResult(
        status="ok",  # Zones are optional
        nearby_count=nearby_count,
        total_count=total_count,
        threshold=max_distance,
        price_available=current_price is not None,
    )

    return DayCheckResult(
        date=today,
        ticker=ticker,
        levels=levels_results,
        conditions=conditions_result,
        zones=zones_result,
        checked_staleness=should_check_staleness,
    )


async def check_day(
    repos: "Repositories",
    ticker: str,
    check_date: date,
    current_price: float | None = None,
) -> DayCheckResult:
    """
    Check if data EXISTED for a specific historical day.

    Used by /backtest/check-availability to verify historical data coverage.
    No staleness checks (irrelevant for historical data).

    Args:
        repos: Repository collection for database access
        ticker: Position ticker to check
        check_date: The historical date to check
        current_price: Current price for zone proximity filtering (optional)

    Returns:
        DayCheckResult with data availability for that day
    """
    # Check levels by source - get levels that existed on this date
    levels_results: dict[str, LevelCheckResult] = {}
    all_levels = await repos.levels.get_levels_for_date(ticker, check_date)

    for source, expected_levels in LEVEL_SOURCES.items():
        present, missing = _check_levels_presence(all_levels, expected_levels)
        status = _determine_level_status(len(present), len(expected_levels))

        levels_results[source] = LevelCheckResult(
            source=source,
            status=status,
            present=present,
            missing=missing,
            expected=expected_levels,
        )

    # Check conditions - did conditions exist for this date?
    has_conditions = await repos.conditions.has_conditions_for_date(ticker, check_date)

    conditions_status = _determine_conditions_status(has_conditions)

    conditions_result = ConditionsCheckResult(
        status=conditions_status,
        has_data=has_conditions,
    )

    # Check zones - get zones that were active on this date
    zones = await repos.zones.get_zones_for_date(ticker, check_date)
    max_distance = C.PROXIMITY_MAX_DISTANCE

    _, nearby_count, total_count = filter_zones_by_proximity(zones, current_price, max_distance)

    zones_result = ZonesCheckResult(
        status="ok",  # Zones are optional
        nearby_count=nearby_count,
        total_count=total_count,
        threshold=max_distance,
        price_available=current_price is not None,
    )

    return DayCheckResult(
        date=check_date,
        ticker=ticker,
        levels=levels_results,
        conditions=conditions_result,
        zones=zones_result,
        checked_staleness=False,  # No staleness for historical
    )


# =============================================================================
# Helper Functions for Data Checks
# =============================================================================


def _check_levels_presence(
    levels_dict: dict,
    expected_levels: list[str],
) -> tuple[list[str], list[str]]:
    """Check which expected levels are present in the levels dict."""
    present = [name for name in expected_levels if name in levels_dict]
    missing = [name for name in expected_levels if name not in levels_dict]
    return present, missing


def _determine_level_status(
    present_count: int,
    expected_count: int,
    stale_count: int = 0,
) -> str:
    """Determine status for level checks."""
    if stale_count > 0:
        return "warning"
    if present_count == expected_count:
        return "ok"
    if present_count >= expected_count // 2:
        return "warning"
    return "error"


def _determine_conditions_status(
    has_conditions: bool,
    stale_minutes: int | None = None,
    stale_threshold: int = 10,
) -> str:
    """Determine status for conditions check."""
    if not has_conditions:
        return "error"
    if stale_minutes is not None and stale_minutes > stale_threshold:
        return "warning"
    return "ok"


def filter_zones_by_proximity(
    zones: list,
    current_price: float | None,
    max_distance: int,
) -> tuple[list, int, int]:
    """Filter zones by distance from current price.

    Args:
        zones: List of zone dicts with direction, top/top_price, bottom/bottom_price
        current_price: Current price for distance calculation (None = no filtering)
        max_distance: Maximum distance in points for zones to be considered relevant

    Returns:
        Tuple of (nearby_zones, nearby_count, total_count)
    """
    if not zones:
        return [], 0, 0

    total_count = len(zones)

    if current_price is None:
        # No price available - can't filter, return all
        return zones, total_count, total_count

    nearby_zones = []
    for zone in zones:
        # Handle both field naming conventions
        zone_top = float(zone.get("top") or zone.get("top_price") or 0)
        zone_bottom = float(zone.get("bottom") or zone.get("bottom_price") or 0)
        direction = zone.get("direction") or zone.get("name")

        # For demand zones, distance is from price to top of zone
        # For supply zones, distance is from bottom of zone to price
        if direction == "demand":
            distance = current_price - zone_top
        else:  # supply
            distance = zone_bottom - current_price

        if abs(distance) <= max_distance:
            nearby_zones.append(zone)

    return nearby_zones, len(nearby_zones), total_count


# =============================================================================
# Live Data Health (API Response Conversion)
# =============================================================================


async def check_live_data_health(
    repos: "Repositories",
) -> "AlertsHealthResponse":
    """
    Check data availability for live trade alert qualification.

    Calls check_latest() for today. Staleness is automatically checked
    only during market hours (before 1pm PT).

    Args:
        repos: Repository collection for database access

    Returns:
        AlertsHealthResponse with status of each data category
    """
    from schemas.responses import AlertsHealthResponse, DataHealthCheck
    from services.profile_config import get_profile_config_service
    from utils.instruments import ALLOWED_POSITION_TICKERS

    # Get position ticker and profile name from active profile
    profile_config = get_profile_config_service()
    position_ticker = ALLOWED_POSITION_TICKERS[0]  # Default to MES1
    profile_name = "No active profile"

    if profile_config:
        try:
            profile = await profile_config.get_active_profile()
            if profile:
                profile_name = str(profile["name"])
                settings = profile.get("settings")
                if isinstance(settings, dict):
                    position = settings.get("position")
                    if isinstance(position, dict) and position.get("ticker"):
                        position_ticker = str(position["ticker"])
        except Exception:
            pass  # Use defaults on error

    # Get current price for zone distance filtering
    current_price: float | None = None
    try:
        current_price = await repos.prices.get_ticker_price(position_ticker)
    except Exception:
        pass  # Price unavailable - zones won't be filtered by distance

    # Use check_latest() for live health - checks current data + staleness
    result = await check_latest(
        repos=repos,
        ticker=position_ticker,
        current_price=current_price,
    )

    # Convert DayCheckResult to AlertsHealthResponse format
    levels_health: dict[str, DataHealthCheck] = {}
    for source, level_result in result.levels.items():
        reason = None
        if level_result.stale:
            reason = f"{len(level_result.stale)} stale levels"
        elif level_result.missing:
            if level_result.status == "warning":
                reason = f"Missing {len(level_result.missing)}: {', '.join(level_result.missing[:3])}{'...' if len(level_result.missing) > 3 else ''}"
            else:
                reason = f"Most levels missing ({len(level_result.present)}/{len(level_result.expected)})"

        levels_health[source] = DataHealthCheck(
            status=level_result.status,
            count=len(level_result.present),
            expected=level_result.expected,
            missing=level_result.missing if level_result.missing else None,
            stale_minutes=level_result.stale_minutes,
            reason=reason,
        )

    # Conditions
    conditions_reason = None
    if result.conditions.status == "error":
        conditions_reason = "No conditions data found"
    elif result.conditions.status == "warning" and result.conditions.stale_minutes:
        conditions_reason = f"Conditions {result.conditions.stale_minutes} min old (threshold: 10)"

    conditions = DataHealthCheck(
        status=result.conditions.status,
        count=1 if result.conditions.has_data else 0,
        last_updated=result.conditions.last_updated,
        stale_minutes=result.conditions.stale_minutes,
        reason=conditions_reason,
    )

    # Zones
    zones_reason = None
    if not result.zones.price_available and result.zones.total_count > 0:
        zones_reason = "Price unavailable for distance filter"

    zones = DataHealthCheck(
        status=result.zones.status,
        count=result.zones.nearby_count,
        total=result.zones.total_count,
        threshold=result.zones.threshold,
        reason=zones_reason,
    )

    # Build warnings list
    warnings: list[str] = []
    for source, health in levels_health.items():
        if health.status != "ok" and health.reason:
            warnings.append(f"Levels ({source}): {health.reason}")
    if conditions.status == "warning" and conditions.stale_minutes:
        warnings.append(f"Conditions data is {conditions.stale_minutes} minutes stale")
    elif conditions.status == "error" and conditions.reason:
        warnings.append(f"Conditions: {conditions.reason}")
    if zones.status != "ok" and zones.reason:
        warnings.append(f"Zones: {zones.reason}")

    return AlertsHealthResponse(
        position_ticker=position_ticker,
        profile=profile_name,
        overall_status=result.overall_status,
        levels=levels_health,
        conditions=conditions,
        zones=zones,
        warnings=warnings,
    )


# =============================================================================
# Backtest Data Availability
# =============================================================================

# Time estimate for backfilling one day of price data (seconds)
# ThetaData API typically takes 2-5 seconds per day
BACKFILL_SECONDS_PER_DAY = 3

# Mapping from alert type field names to trade alert source codes
# Some alert types have multiple source codes (e.g., REV and REVM for reversals)
ALERT_TYPE_TO_SOURCES = {
    "reversals": ["REV", "REVM"],  # REVM = manually submitted REV
    "death_cross": ["MAC"],
    "golden_cross": ["MAC"],
    "orb": ["ORB"],
    "fvg_reversal": ["FVGREV"],
}

# Progress callback type: (message: str, percent_complete: int) -> None
ProgressCallback = Callable[[str, int], None]


class DataType(str, Enum):
    """Types of data that can be required."""

    PRICES = "prices"
    LEVELS = "levels"
    ZONES = "zones"
    TRADE_ALERTS = "trade_alerts"
    CONDITIONS = "conditions"  # Market conditions for qualification


class AvailabilityStatus(str, Enum):
    """Status of data availability."""

    OK = "ok"  # All expected data present
    PARTIAL = "partial"  # Some data present but gaps exist
    MISSING = "missing"  # No data found


class Priority:
    """Priority levels for data requirements (lower = more critical)."""

    TRADE_ALERTS = 0  # Must have trade alerts to backtest
    POSITION = 1  # Core price data for the traded instrument
    EXIT_CONDITIONS = 2  # Exit logic (levels, zones, EMA exit)

    @staticmethod
    def label(priority: int) -> str:
        return {
            0: "Trade Alerts",
            1: "Position",
            2: "Exit Conditions",
        }.get(priority, "Other")


@dataclass
class DataRequirement:
    """A single data requirement extracted from a profile."""

    data_type: DataType
    ticker: str
    name: str | None = None  # For levels: "5m8EMA", etc.
    source: str = ""  # Where this requirement came from (for debugging)
    priority: int = Priority.EXIT_CONDITIONS  # Default to lowest priority

    def __hash__(self) -> int:
        return hash((self.data_type, self.ticker, self.name))

    def __eq__(self, other: object) -> bool:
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
    profile_settings: ProfileSettings | dict[str, Any],
) -> list[DataRequirement]:
    """
    Extract all data requirements from a trading profile.

    Requirements are extracted in priority order:
    0. Trade alerts - must have alerts to backtest
    1. Position ticker - core price data (ONLY position ticker - no cross-ticker price checks)
    2. Exit conditions (levels/zones only) - trade management

    Note: Price data is only checked for the position ticker because trade management
    currently doesn't support cross-ticker exits (e.g., "exit MES1 when SPX hits VWAP").

    Args:
        profile_settings: ProfileSettings model or raw dict (for backward compatibility)

    Returns:
        List of DataRequirement objects (deduplicated, priority-ordered)
    """
    # Use dict to dedupe while preserving priority order
    requirements: dict[tuple[DataType, str, str | None], DataRequirement] = {}

    # Handle both typed ProfileSettings and legacy dicts
    if isinstance(profile_settings, ProfileSettings):
        position_ticker = profile_settings.position.ticker
        exit_settings = profile_settings.management.exit_settings
        # Legacy fields don't exist in typed model
        legacy_ema_settings = None
    else:
        position = profile_settings.get("position", {})
        position_ticker = position.get("ticker")
        if not position_ticker:
            raise ValueError("Profile settings missing required 'position.ticker' field")
        management = profile_settings.get("management", {})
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

    # --- Priority 2: Position ticker (core price data) ---
    # Only check prices for position ticker - we don't support cross-ticker trade management
    req = DataRequirement(
        data_type=DataType.PRICES,
        ticker=position_ticker,
        source="position.ticker",
        priority=Priority.POSITION,
    )
    requirements[(req.data_type, req.ticker, req.name)] = req

    # --- Priority 3: Exit conditions (levels/zones only, not prices) ---
    if exit_settings:
        # Convert to dict for _extract_from_exit_settings (handles both typed and dict)
        if isinstance(exit_settings, dict):
            exit_dict = exit_settings
        else:
            exit_dict = exit_settings.model_dump()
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

    # --- Qualification data: levels by source, conditions, and zones ---
    # Levels by source (KDL, MPL, MA) are required for qualification proximity checks
    for source_name in LEVEL_SOURCES:
        req = DataRequirement(
            data_type=DataType.LEVELS,
            ticker=position_ticker,
            name=source_name,  # Just the acronym: KDL, MPL, MA
            source=f"qualification.levels.{source_name}",
            priority=Priority.EXIT_CONDITIONS,
        )
        requirements[(req.data_type, req.ticker, req.name)] = req

    # Market conditions are required for qualification (volatility, momentum, etc.)
    req = DataRequirement(
        data_type=DataType.CONDITIONS,
        ticker=position_ticker,
        source="qualification.conditions",
        priority=Priority.EXIT_CONDITIONS,
    )
    requirements[(req.data_type, req.ticker, req.name)] = req

    # FVG zones are optional but used for proximity qualification
    req = DataRequirement(
        data_type=DataType.ZONES,
        ticker=position_ticker,
        source="qualification.zones",
        priority=Priority.EXIT_CONDITIONS,
    )
    requirements[(req.data_type, req.ticker, req.name)] = req

    return list(requirements.values())


def _extract_from_exit_settings(
    exit_settings: dict[str, Any],
    requirements: dict[tuple[DataType, str, str | None], DataRequirement],
    source_prefix: str,
    default_ticker: str = "MES1",
) -> None:
    """
    Extract requirements from an ExitSettings object.

    Only extracts LEVELS and ZONES requirements - price data is handled separately
    (only for position ticker). This is because trade management doesn't currently
    support cross-ticker price-based exits.

    If watch_ticker is not specified in a condition, defaults to the position ticker.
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

        # Note: Static price and points-from-entry exits don't need separate price
        # data checking - they use the position ticker's price which is always checked


def _count_trading_days(start_date: date, end_date: date, ticker: str) -> int:
    """
    Count trading days (excluding weekends and holidays) in a date range.

    Uses pandas_market_calendars for holiday-aware counting.

    Args:
        start_date: Start of range
        end_date: End of range
        ticker: Symbol to determine exchange calendar (NYSE for SPX, CME for MES1)

    Returns:
        Number of trading days
    """
    return len(get_trading_days(start_date, end_date, ticker))


def estimate_backfill_time(start_date: date, end_date: date, ticker: str) -> int:
    """Estimate seconds needed to backfill price data for a date range."""
    trading_days = _count_trading_days(start_date, end_date, ticker)
    return trading_days * BACKFILL_SECONDS_PER_DAY


async def _get_first_alert_times(
    db_pool: "asyncpg.Pool[asyncpg.Record]",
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

    alert_repo = AlertRepository(db_pool)
    return await alert_repo.get_first_alert_time_per_day(
        start_date, end_date, list(usable_alert_pairs)
    )


async def _fetch_and_backfill_prices_for_range(
    db_pool: "asyncpg.Pool[asyncpg.Record]",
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
    total_expected = 0
    total_actual = 0
    total_gaps = 0
    days_checked = 0

    # Get actual trading days (excludes weekends and holidays)
    trading_days_list = get_trading_days(start_date, end_date, ticker)
    total_trading_days = len(trading_days_list)

    for current in trading_days_list:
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
    db_pool: "asyncpg.Pool[asyncpg.Record]",
    ticker: str,
    level_name: str,
    start_date: date,
    end_date: date,
) -> AvailabilityResult:
    """Check if a specific level exists for the date range."""
    # Query for level data in the date range via repository
    level_repo = LevelRepository(db_pool)
    count = await level_repo.count_days_with_level(ticker, level_name, start_date, end_date)

    # Count expected trading days (excludes weekends and holidays)
    expected_days = _count_trading_days(start_date, end_date, ticker)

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


async def _check_levels_by_source(
    db_pool: "asyncpg.Pool[asyncpg.Record]",
    ticker: str,
    source_name: str,
    start_date: date,
    end_date: date,
) -> AvailabilityResult:
    """Check if levels from a specific source exist for the date range.

    Args:
        db_pool: Database connection pool
        ticker: Position ticker
        source_name: Level source (e.g., "KDL", "MPL", "MA")
        start_date: Start of date range
        end_date: End of date range

    Returns:
        AvailabilityResult with counts per level name
    """
    expected_levels = LEVEL_SOURCES.get(source_name, [])
    if not expected_levels:
        return AvailabilityResult(
            requirement=DataRequirement(
                data_type=DataType.LEVELS,
                ticker=ticker,
                name=source_name,  # Clean key: KDL, MPL, MA
                source="",
            ),
            status=AvailabilityStatus.OK,
            available=0,
            expected=0,
            missing=0,
            coverage_pct=100.0,
            details=f"No expected levels for source {source_name}",
        )

    level_repo = LevelRepository(db_pool)
    level_counts = await level_repo.count_levels_by_names(
        ticker, expected_levels, start_date, end_date
    )

    # Count levels that have data for at least one day
    present_count = sum(1 for name in expected_levels if level_counts.get(name, 0) > 0)
    missing_names = [name for name in expected_levels if level_counts.get(name, 0) == 0]

    if not missing_names:
        status = AvailabilityStatus.OK
    elif present_count >= len(expected_levels) // 2:
        # More than half present - warning
        status = AvailabilityStatus.PARTIAL
    else:
        # Most missing - error
        status = AvailabilityStatus.MISSING

    coverage_pct = (present_count / len(expected_levels) * 100) if expected_levels else 100.0

    # Build details string with present/missing info
    if not missing_names:
        details = f"{present_count}/{len(expected_levels)} levels"
    else:
        details = f"{present_count}/{len(expected_levels)} levels (missing: {', '.join(missing_names[:3])}{'...' if len(missing_names) > 3 else ''})"

    return AvailabilityResult(
        requirement=DataRequirement(
            data_type=DataType.LEVELS,
            ticker=ticker,
            name=source_name,  # Clean key: KDL, MPL, MA
            source="",
        ),
        status=status,
        available=present_count,
        expected=len(expected_levels),
        missing=len(missing_names),
        coverage_pct=round(coverage_pct, 1),
        details=details,
    )


async def _check_zone_availability(
    db_pool: "asyncpg.Pool[asyncpg.Record]",
    ticker: str,
    start_date: date,
    end_date: date,
) -> AvailabilityResult:
    """Check if zones exist within proximity threshold for the date range.

    Uses the same PROXIMITY_MAX_DISTANCE as live health and qualification.
    Gets the most recent price for the ticker to filter zones by distance.
    """
    from repositories.prices import PriceRepository

    zone_repo = ZoneRepository(db_pool)
    price_repo = PriceRepository(db_pool)
    max_distance = C.PROXIMITY_MAX_DISTANCE

    # Get all zones for the date range
    all_zones = await zone_repo.get_zones_for_date_range(ticker, start_date, end_date)

    # Get most recent price for distance filtering
    current_price = await price_repo.get_ticker_price(ticker)

    # Use shared function to filter zones by proximity
    _, nearby_count, total_count = filter_zones_by_proximity(all_zones, current_price, max_distance)

    # Zones are optional - having none is okay
    status = AvailabilityStatus.OK

    # Details includes threshold for frontend to format as needed
    if total_count == 0:
        details = "No active zones"
    elif current_price is None:
        details = f"{nearby_count} zones (price unavailable for filtering)"
    else:
        details = f"{nearby_count} of {total_count} zones within {max_distance} pts"

    return AvailabilityResult(
        requirement=DataRequirement(
            data_type=DataType.ZONES,
            ticker=ticker,
            source="",
        ),
        status=status,
        available=nearby_count,
        expected=total_count,  # Total zones before filtering
        missing=0,
        coverage_pct=100.0 if nearby_count > 0 else 0.0,
        details=details,
    )


async def _check_conditions_availability(
    db_pool: "asyncpg.Pool[asyncpg.Record]",
    ticker: str,
    start_date: date,
    end_date: date,
) -> AvailabilityResult:
    """Check if market conditions data exists for the date range."""
    conditions_repo = ConditionsRepository(db_pool)
    days_with_data = await conditions_repo.count_days_with_conditions(ticker, start_date, end_date)
    expected_days = _count_trading_days(start_date, end_date, ticker)

    if expected_days == 0:
        status = AvailabilityStatus.OK
        coverage = 100.0
    elif days_with_data == 0:
        status = AvailabilityStatus.MISSING
        coverage = 0.0
    elif days_with_data >= expected_days * 0.8:
        status = AvailabilityStatus.OK
        coverage = min(100.0, (days_with_data / expected_days) * 100)
    else:
        status = AvailabilityStatus.PARTIAL
        coverage = (days_with_data / expected_days) * 100

    return AvailabilityResult(
        requirement=DataRequirement(
            data_type=DataType.CONDITIONS,
            ticker=ticker,
            source="",
        ),
        status=status,
        available=days_with_data,
        expected=expected_days,
        missing=max(0, expected_days - days_with_data),
        coverage_pct=coverage,
        details=f"Conditions data for {days_with_data}/{expected_days} days",
    )


def _build_usable_alert_pairs(
    profile_settings: ProfileSettings | dict[str, Any], position_ticker: str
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
        for alert_type_name, source_codes in ALERT_TYPE_TO_SOURCES.items():
            config = getattr(alert_types, alert_type_name, None)
            if config is None:
                enabled = alert_type_name != "orb"
                ticker = position_ticker
            else:
                enabled = config.enabled
                ticker = config.trade_alert_ticker or position_ticker
            if enabled:
                for source_code in source_codes:
                    usable_pairs.add((source_code, ticker))
    else:
        # Legacy dict path (for callers not yet migrated)
        qualification = profile_settings.get("qualification", {})
        alert_types = qualification.get("alert_types", {})
        for alert_type_name, source_codes in ALERT_TYPE_TO_SOURCES.items():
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
                for source_code in source_codes:
                    usable_pairs.add((source_code, ticker))

    return usable_pairs


async def _check_trade_alerts_availability(
    db_pool: "asyncpg.Pool[asyncpg.Record]",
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
    alert_repo = AlertRepository(db_pool)

    # Get all trade alerts in the date range, grouped by ticker and source
    all_alerts = await alert_repo.get_trade_alerts_grouped(start_date, end_date)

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
        days_with_alerts = await alert_repo.count_days_with_usable_alerts(
            start_date, end_date, usable_pairs
        )
    else:
        days_with_alerts = await alert_repo.count_days_with_alerts(
            ticker, None, start_date, end_date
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

    # Count expected trading days (excludes weekends and holidays)
    expected_days = _count_trading_days(start_date, end_date, ticker)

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
    db_pool: "asyncpg.Pool[asyncpg.Record]",
    profile_name: str,
    profile_settings: dict[str, Any],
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
    position_ticker = position.get("ticker")
    if not position_ticker:
        raise ValueError("Profile settings missing required 'position.ticker' field")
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
    trading_days = _count_trading_days(start_date, end_date, position_ticker)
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
            # Level requirements must have a name
            assert req.name is not None, f"Level requirement missing name: {req}"

            # Check if this is a source-based check (e.g., "KDL", "MPL", "MA")
            if req.name in LEVEL_SOURCES:
                result = await _check_levels_by_source(
                    db_pool, req.ticker, req.name, start_date, end_date
                )
            else:
                # Specific level name (legacy/exit settings)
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

        elif req.data_type == DataType.CONDITIONS:
            result = await _check_conditions_availability(db_pool, req.ticker, start_date, end_date)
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
    db_pool: "asyncpg.Pool[asyncpg.Record]",
    profile_settings: dict[str, Any],
    backtest_date: date,
    tz: pytz.BaseTzInfo,
) -> list[TradeAlertForBacktest]:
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
