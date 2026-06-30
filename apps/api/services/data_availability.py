"""
Data Availability Service

Validates that all required data exists before running a backtest.
Extracts ticker dependencies from trading profiles and checks availability.

Price data must be pre-loaded in DB (via IBKR or Databento).

Usage:
    result = await check_backtest_requirements(
        db_pool, profile_name, profile_settings, date_range,
        on_progress=lambda msg, pct: print(f"{pct}%: {msg}")
    )
    if not result.can_proceed:
        print(result.summary)  # Shows what's missing
"""

from dataclasses import dataclass, field
from datetime import date, datetime, time
from enum import Enum
from typing import TYPE_CHECKING, Callable, Literal, Mapping, Optional, cast


from constants.levels import (
    COMPUTED_LEVELS_BY_SOURCE,
    DYNAMIC_SOURCES,
    LEVEL_SOURCES,
    OVERNIGHT_LEVELS,
    PRIMARY_SOURCES,
    PRIOR_DAY_LEVELS,
    SECONDARY_SOURCES,
)
from constants.market import PT_TZ, RTH_CLOSE_TIME

if TYPE_CHECKING:
    import asyncpg

    from schemas.responses import AlertsHealthResponse, DataHealthResponse

from domain.types import JsonValue, LevelLookupDict, TradeAlertForBacktest, ZoneSummaryRow
from repositories.alerts import AlertRepository
from repositories.levels import LevelRepository
from repositories.zones import ZoneRepository
from schemas.trading_profiles import ExitSettings, ProfileSettings
from services.historical_prices import get_historical_prices
from utils.instruments import get_trading_days
from utils.logger import log_debug, log_info, log_warning

if TYPE_CHECKING:
    from repositories import Repositories

# =============================================================================
# Qualification Data Requirements
# =============================================================================
# Level sources and tier definitions are in constants/levels.py (centralized registry).
# This file defines staleness thresholds, conditions fields, and check logic.

# Staleness thresholds (minutes) during market hours
STALE_THRESHOLD_DYNAMIC_LEVELS = 5  # EMAs should update frequently
STALE_THRESHOLD_PRIOR_DAY_LEVELS = 30 * 60  # 30 hours — prior-day levels arrive at 15:05 PT

# Default zone proximity threshold for data availability checks.
# Matches ZONE_HEALTH_MAX_DISTANCE constant in _qualification.py (50.0).
ZONE_PROXIMITY_THRESHOLD = 50


# =============================================================================
# Check Result Dataclasses
# =============================================================================


@dataclass
class LevelCheckResult:
    """Result of checking levels for a single source (KDL, POC, MA) on one day."""

    source: str  # KDL, POC, MA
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
    levels: dict[str, LevelCheckResult]  # Keyed by source: KDL, POC, MA
    conditions: ConditionsCheckResult
    zones: ZonesCheckResult
    # Staleness info (only for today during market hours)
    checked_staleness: bool = False

    @property
    def overall_status(self) -> str:
        """Determine overall status with source classification awareness.

        - error: Any primary source (KDL, POC) has error status
        - degraded: Any secondary source (MA, RVW, 2DVW) entirely missing, or no conditions
        - warning: Partial data or stale data
        - ok: Everything present and fresh
        """
        for source_name, result in self.levels.items():
            if source_name in PRIMARY_SOURCES and result.status == "error":
                return "error"
        for source_name, result in self.levels.items():
            if source_name in SECONDARY_SOURCES and result.status == "error":
                return "degraded"
        # Conditions no longer degrade status — CF is auto-calculated from price ticks
        all_statuses = [r.status for r in self.levels.values()]
        all_statuses.append(self.zones.status)
        if "warning" in all_statuses:
            return "warning"
        return "ok"

    @property
    def has_all_required_data(self) -> bool:
        """True if no errors (warnings are acceptable)."""
        return self.overall_status != "error"

    def serialize(self) -> dict[str, JsonValue]:
        """Serialize to a dict compatible with ContextDataDay Pydantic model.

        Levels are serialized to DataHealthResponse-compatible shape (same as
        the live Levels Data indicator), so the frontend can reuse the same
        DataHealthCheck type and StatusDot/HealthRow components.
        """
        levels: dict[str, JsonValue] = {}
        for source, result in self.levels.items():
            entry: dict[str, JsonValue] = {
                "status": result.status,
                "count": len(result.present),
                "expected": cast(JsonValue, result.expected),
            }
            if result.missing:
                entry["missing"] = cast(JsonValue, result.missing)
            if result.stale:
                entry["stale_minutes"] = result.stale_minutes
            # Attach auto-calculated levels for mixed sources (e.g., RVW)
            if source in COMPUTED_LEVELS_BY_SOURCE:
                entry["auto_calculated"] = cast(JsonValue, COMPUTED_LEVELS_BY_SOURCE[source])
            levels[source] = cast(JsonValue, entry)

        # Add entries for fully-computed sources (MA, 2DVW) not in LEVEL_SOURCES
        for source, computed_names in COMPUTED_LEVELS_BY_SOURCE.items():
            if source not in levels:
                levels[source] = cast(
                    JsonValue,
                    {
                        "status": "ok",
                        "count": 0,
                        "expected": [],
                        "auto_calculated": computed_names,
                    },
                )

        conditions: dict[str, JsonValue] = {
            "status": "ok",  # CF is auto-calculated, no COND dependency
            "count": 0,
            "auto_calculated": cast(JsonValue, ["Bull CF", "Bear CF"]),
        }

        zones: dict[str, JsonValue] = {
            "status": self.zones.status,
            "count": self.zones.nearby_count,
            "total": self.zones.total_count,
        }

        return {
            "date": self.date.isoformat(),
            "overall_status": self.overall_status,
            "levels": cast(JsonValue, levels),
            "conditions": cast(JsonValue, conditions),
            "zones": cast(JsonValue, zones),
        }

    def format_log(self) -> str:
        """Compact one-liner for backtest log output."""
        parts: list[str] = []
        for source, result in self.levels.items():
            count = len(result.present)
            expected = len(result.expected)
            if result.missing:
                missing_str = ", ".join(result.missing[:3])
                if len(result.missing) > 3:
                    missing_str += "..."
                parts.append(
                    f"{source} {result.status} ({count}/{expected}, missing: {missing_str})"
                )
            else:
                parts.append(f"{source} {result.status} ({count}/{expected})")

        # Log fully-computed sources not in LEVEL_SOURCES
        for source in COMPUTED_LEVELS_BY_SOURCE:
            if source not in self.levels:
                parts.append(f"{source} auto-calculated")

        parts.append("CF auto-calculated")
        parts.append(f"Zones: {self.zones.nearby_count}/{self.zones.total_count}")

        return "Context: " + " | ".join(parts)


# =============================================================================
# Live and Historical Check Functions
# =============================================================================


def _is_market_hours() -> bool:
    """Check if current time is during market hours (before 1pm PT)."""
    now_pt = datetime.now(PT_TZ)
    return now_pt.time() < RTH_CLOSE_TIME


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

    now = datetime.now(PT_TZ)

    # Check levels by source - get CURRENT levels
    levels_results: dict[str, LevelCheckResult] = {}
    all_levels = await repos.levels.get_levels_as_dict(ticker)
    is_sunday = today.weekday() == 6

    for source, source_levels in LEVEL_SOURCES.items():
        # Sunday has no overnight session — don't expect on_high/on_low
        expected_levels = (
            [l for l in source_levels if l not in OVERNIGHT_LEVELS] if is_sunday else source_levels
        )
        present, missing = _check_levels_presence(all_levels, expected_levels)

        stale: list[str] = []
        max_stale_minutes: int | None = None

        def _check_staleness(
            names: list[str], threshold_minutes: float
        ) -> tuple[list[str], int | None]:
            found_stale: list[str] = []
            max_age: int | None = None
            for n in names:
                level_data = all_levels[n]
                created_at = level_data.get("created_at") if isinstance(level_data, dict) else None
                if not isinstance(created_at, datetime):
                    continue
                age_minutes = (now - created_at.astimezone(now.tzinfo)).total_seconds() / 60
                if age_minutes > threshold_minutes:
                    found_stale.append(n)
                    if max_age is None or age_minutes > max_age:
                        max_age = int(age_minutes)
            return found_stale, max_age

        if should_check_staleness and source in DYNAMIC_SOURCES:
            s, m = _check_staleness(present, STALE_THRESHOLD_DYNAMIC_LEVELS)
            stale.extend(s)
            if m is not None and (max_stale_minutes is None or m > max_stale_minutes):
                max_stale_minutes = m

        # Prior-day levels arrive at 15:05 PT daily — flag if older than 30 hours
        prior_day_present = [n for n in present if n in PRIOR_DAY_LEVELS]
        if prior_day_present:
            s, m = _check_staleness(prior_day_present, STALE_THRESHOLD_PRIOR_DAY_LEVELS)
            stale.extend(s)
            if m is not None and (max_stale_minutes is None or m > max_stale_minutes):
                max_stale_minutes = m

        # For KDL RTH session levels, enforce they were reported after 14:55 PT
        # (from the 15:00 PT ON-session alert, not stale data from RTH open at 06:35)
        RTH_LEVEL_MIN_TIME = time(14, 55)
        if source == "KDL":
            for name in present:
                if name in PRIOR_DAY_LEVELS and name not in stale:
                    level_data = all_levels[name]
                    created_at = (
                        level_data.get("created_at") if isinstance(level_data, dict) else None
                    )
                    if isinstance(created_at, datetime):
                        created_at_pt = created_at.astimezone(PT_TZ)
                        if created_at_pt.time() < RTH_LEVEL_MIN_TIME:
                            stale.append(name)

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

    # Conviction fading is auto-calculated from price data (no COND indicator dependency)
    conditions_result = ConditionsCheckResult(
        status="ok",
        has_data=True,
    )

    # Check zones - get CURRENT active zones
    zones = await repos.zones.get_current_zones(ticker)
    max_distance = ZONE_PROXIMITY_THRESHOLD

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
    is_sunday = check_date.weekday() == 6

    for source, source_levels in LEVEL_SOURCES.items():
        # Sunday has no overnight session — don't expect on_high/on_low
        expected_levels = (
            [l for l in source_levels if l not in OVERNIGHT_LEVELS] if is_sunday else source_levels
        )
        present, missing = _check_levels_presence(all_levels, expected_levels)
        status = _determine_level_status(len(present), len(expected_levels))

        levels_results[source] = LevelCheckResult(
            source=source,
            status=status,
            present=present,
            missing=missing,
            expected=expected_levels,
        )

    # Conviction fading is auto-calculated from price data (no COND indicator dependency)
    conditions_result = ConditionsCheckResult(
        status="ok",
        has_data=True,
    )

    # Check zones - get zones that were active on this date
    zones = await repos.zones.get_zones_for_date(ticker, check_date)
    max_distance = ZONE_PROXIMITY_THRESHOLD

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


async def check_day_from_pool(
    db_pool: "asyncpg.Pool[asyncpg.Record]",
    ticker: str,
    check_date: date,
    current_price: float | None = None,
) -> DayCheckResult:
    """Convenience wrapper that creates Repositories from a db pool.

    Used by backtest_service.py which cannot import repositories directly
    (architecture contract) but can call through this service facade.
    """
    from repositories import Repositories

    repos = Repositories(db_pool)
    return await check_day(repos, ticker, check_date, current_price=current_price)


# =============================================================================
# Helper Functions for Data Checks
# =============================================================================


def _check_levels_presence(
    levels_dict: Mapping[str, LevelLookupDict],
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


def filter_zones_by_proximity(
    zones: list[ZoneSummaryRow],
    current_price: float | None,
    max_distance: int,
) -> tuple[list[ZoneSummaryRow], int, int]:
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
        # ZoneSummaryRow has top/bottom as Decimal, direction as str
        zone_top = float(zone["top"])
        zone_bottom = float(zone["bottom"])
        direction = zone["direction"]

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
    from schemas.responses import AlertsHealthResponse, DataHealthResponse
    from services.profile_config import get_profile_config_service
    from utils.instruments import ALLOWED_POSITION_TICKERS

    # Get position ticker and profile name from active profile
    profile_config = get_profile_config_service()
    position_ticker = ALLOWED_POSITION_TICKERS[0]  # Default to MES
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
    levels_health: dict[str, DataHealthResponse] = {}
    for source, level_result in result.levels.items():
        reason = None
        if level_result.stale:
            reason = f"Stale: {', '.join(level_result.stale)}"
        elif level_result.missing:
            if level_result.status == "warning":
                reason = f"Missing {len(level_result.missing)}: {', '.join(level_result.missing[:3])}{'...' if len(level_result.missing) > 3 else ''}"
            else:
                reason = f"Most levels missing ({len(level_result.present)}/{len(level_result.expected)})"

        # Attach auto-calculated levels for mixed sources (e.g., RVW)
        auto_calculated = COMPUTED_LEVELS_BY_SOURCE.get(source)

        levels_health[source] = DataHealthResponse(
            status=level_result.status,
            count=len(level_result.present),
            expected=level_result.expected,
            missing=level_result.missing if level_result.missing else None,
            stale=level_result.stale if level_result.stale else None,
            stale_minutes=level_result.stale_minutes,
            reason=reason,
            auto_calculated=auto_calculated,
        )

    # Add entries for fully-computed sources (MA, 2DVW) not in LEVEL_SOURCES
    for source, computed_names in COMPUTED_LEVELS_BY_SOURCE.items():
        if source not in levels_health:
            levels_health[source] = DataHealthResponse(
                status="ok",
                count=0,
                expected=[],
                auto_calculated=computed_names,
            )

    # Conditions — CF is auto-calculated from price ticks, no COND dependency
    conditions = DataHealthResponse(
        status="ok",
        count=0,
        auto_calculated=["Bull CF", "Bear CF"],
    )

    # Zones
    zones_reason = None
    if not result.zones.price_available and result.zones.total_count > 0:
        zones_reason = "Price unavailable for distance filter"

    zones = DataHealthResponse(
        status=result.zones.status,
        count=result.zones.nearby_count,
        total=result.zones.total_count,
        threshold=result.zones.threshold,
        reason=zones_reason,
    )

    overlays, overlay_warnings = await _check_overlay_health(repos)

    # Build warnings list
    warnings: list[str] = []
    for source, health in levels_health.items():
        if health.status != "ok" and health.reason:
            warnings.append(f"Levels ({source}): {health.reason}")
    if zones.status != "ok" and zones.reason:
        warnings.append(f"Zones: {zones.reason}")
    warnings.extend(overlay_warnings)

    return AlertsHealthResponse(
        position_ticker=position_ticker,
        profile=profile_name,
        overall_status=result.overall_status,
        levels=levels_health,
        conditions=conditions,
        zones=zones,
        overlays=overlays,
        warnings=warnings,
    )


# Confluence directional overlays — RSIDIR (Adaptive RSI) and TRCDIR (Trend Regime
# Change) feed the native confluence engine, not the levels table. Surface their
# freshness in the Levels-Data panel so the operator can confirm both indicators are
# wired (added to an "Any alert() function call" alert). Advisory-only: a missing or
# stale overlay never escalates overall_status — it only warns when the engine is
# enabled and actually uses that overlay.
_OVERLAY_FEEDS = [("RSIDIR", "Adaptive RSI"), ("TRCDIR", "Trend Regime")]


async def _check_overlay_health(
    repos: "Repositories",
) -> "tuple[dict[str, DataHealthResponse], list[str]]":
    from schemas.responses import DataHealthResponse
    from services.confluence_settings import load_confluence_config
    from utils.time import now_pt

    cfg = await load_confluence_config(repos.system_settings)
    used = {"RSIDIR": cfg.use_rsi_overlay, "TRCDIR": cfg.use_trc_overlay}
    now = now_pt()

    overlays: dict[str, DataHealthResponse] = {}
    warnings: list[str] = []
    for source, label in _OVERLAY_FEEDS:
        row = await repos.directional_states.get(cfg.ticker, source)
        if row is None:
            overlays[source] = DataHealthResponse(
                status="error", expected=[label], reason="No feed received"
            )
            if cfg.enabled and used[source]:
                warnings.append(f"Overlay ({label}): no feed received")
            continue

        created = row["created_at"]
        age_min = int((now - created).total_seconds() / 60)
        direction = str(row["direction"])
        stale = age_min > cfg.overlay_stale_min
        overlays[source] = DataHealthResponse(
            status="warning" if stale else "ok",
            expected=[label],
            last_updated=created.isoformat(),
            stale_minutes=age_min if stale else None,
            reason=(f"Stale {age_min}m — last {direction}" if stale else f"Live — {direction}"),
        )

    return overlays, warnings


# =============================================================================
# Backtest Data Availability
# =============================================================================

# Time estimate for checking one day of price data (seconds)
CHECK_SECONDS_PER_DAY = 1

# Mapping from alert type field names to trade alert source codes.
# Only sources here participate in profile-driven trade qualification.
ALERT_TYPE_TO_SOURCES = {
    "fvgrev": ["FVGREV"],
    "fvgcbo": ["FVGCBO"],
    "lrctag": ["LRCTAG"],
    "htfpvtswp": ["HTFPVTSWP"],
    "ematag": ["EMATAG"],
}

# Sources stored in trade_alerts for TTS + Alerts-page visibility only.
# These NEVER open trades — no profile toggle exists and the qualifier
# short-circuits them with action="tts_only". Any code that treats these
# as trade-opening sources is a bug.
#   NWC                             — noteworthy-candles.pine "noteworthy candle" heads-up
#                                     (formation type rides in payload SUBTYPE/LABEL)
#   BBREV_CROSS/DIV_SPX             — SPX 0DTE info alerts (manual options)
#   LRCTAG                          — linreg σ-band tag (informational)
TTS_ONLY_SOURCES: frozenset[str] = frozenset(
    {
        "NWC",
        # BBREV_CROSS (futures) was previously a trade-opening pathway via
        # qualification.alert_types.bbrev. Now retained as a TTS / Alerts-page
        # informational source only — qualifier short-circuits with "tts_only"
        # so alerts still appear and announce but never open trades.
        "BBREV_CROSS",
        "BBREV_CROSS_SPX",
        "BBREV_DIV_SPX",
        "POCHVNTAG",
        "VMVTREV",
        "VMVTREG",
        "LRCTAG",
        "HTFPVTSWP",
        # PB Weighted AD zero-line cross — informational market-tone context.
        "ADZX",
        # PB Trend Regime Change — 1m-200-SMA-dot regime flip (informational).
        "TRC",
    }
)

# TTS-only sources that still store + count as liveness but are no longer
# surfaced on the Alerts page. VMVTREG was retired 2026-06-13 (TTS + push
# dropped, lagged too much) in favor of TRC; its alerts remain in the table
# (and feed PB_VMVT liveness) but are hidden from the display.
_HIDDEN_FROM_ALERTS_PAGE: frozenset[str] = frozenset({"VMVTREG"})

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
    POSITION = 1  # Core price data for the traded instrument
    EXIT_CONDITIONS = 2  # Exit logic (levels, zones)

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
    name: str | None = None  # For levels: source acronym like "KDL", "POC", "MA"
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
        """True if enough data exists to run the backtest.

        Trade alerts are the only hard requirement: without them there is
        nothing to replay. Price coverage is no longer checked here (removed
        2026-02-08 — gaps are detected during event replay and reported
        post-run), so it does not gate proceeding.
        """
        alert_results = [
            r for r in self.results if r.requirement.data_type == DataType.TRADE_ALERTS
        ]
        if not alert_results:
            return False
        for r in alert_results:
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
                    "Note: Some data gaps exist. Backtest will run but results may be incomplete."
                )
            else:
                lines.append("Status: READY")
        else:
            lines.append("Status: CANNOT PROCEED")
            lines.append("")
            lines.append(
                "No trade alerts found for this backtest. "
                "Without trade alerts there is nothing to replay."
            )
            # Show which tickers are missing alerts
            missing = [
                r
                for r in self.results
                if r.status == AvailabilityStatus.MISSING
                and r.requirement.data_type == DataType.TRADE_ALERTS
            ]
            if missing:
                lines.append("")
                lines.append("Missing trade alerts for:")
                for r in missing:
                    lines.append(f"  - {r.requirement.ticker}")

        return "\n".join(lines)


def extract_requirements_from_profile(
    profile_settings: ProfileSettings,
) -> list[DataRequirement]:
    """
    Extract all data requirements from a trading profile.

    Requirements are extracted in priority order:
    0. Trade alerts - must have alerts to backtest
    1. Position ticker - core price data (ONLY position ticker - no cross-ticker price checks)
    2. Exit conditions (levels/zones only) - trade management

    Note: Price data is only checked for the position ticker because trade management
    currently doesn't support cross-ticker exits (e.g., "exit MES when SPX hits VWAP").

    Args:
        profile_settings: ProfileSettings model

    Returns:
        List of DataRequirement objects (deduplicated, priority-ordered)
    """
    # Use dict to dedupe while preserving priority order
    requirements: dict[tuple[DataType, str, str | None], DataRequirement] = {}

    position_ticker = profile_settings.position.ticker

    # --- Priority 0: Trade alerts (most critical - can't backtest without alerts) ---
    req = DataRequirement(
        data_type=DataType.TRADE_ALERTS,
        ticker=position_ticker,
        source="position.ticker",
        priority=Priority.TRADE_ALERTS,
    )
    requirements[(req.data_type, req.ticker, req.name)] = req

    # Exit settings are per-source under qualification.alert_types now; current
    # ExitSettings carry no level/zone data requirements, so there is nothing to
    # extract (the old _extract_from_exit_settings call was a documented no-op).

    # --- Qualification data: levels by source, conditions, and zones ---
    # Levels by source (KDL, POC, MA) are required for qualification proximity checks
    for source_name in LEVEL_SOURCES:
        req = DataRequirement(
            data_type=DataType.LEVELS,
            ticker=position_ticker,
            name=source_name,  # Just the acronym: KDL, POC, MA
            source=f"qualification.levels.{source_name}",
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
    exit_settings: ExitSettings,
    requirements: dict[tuple[DataType, str, str | None], DataRequirement],
    source_prefix: str,
    default_ticker: str,
) -> None:
    """
    Extract requirements from an ExitSettings object.

    Most exit settings use simple numeric values (points, percentages) and don't
    require specific database lookups.

    Exit types and their requirements:
    - stop_loss: StopLossSettings (no DB requirement)
    - take_profit: TakeProfitSettings (no DB requirement)
    - targets: Take-profit targets (no DB requirement)
    """
    # Currently no exit settings require DB lookups.
    # Kept for future extensibility if level-based exits are added.
    pass


def _count_trading_days(start_date: date, end_date: date, ticker: str) -> int:
    """
    Count trading days (excluding weekends and holidays) in a date range.

    Uses pandas_market_calendars for holiday-aware counting.

    Args:
        start_date: Start of range
        end_date: End of range
        ticker: Symbol to determine exchange calendar (NYSE for SPX, CME for MES)

    Returns:
        Number of trading days
    """
    return len(get_trading_days(start_date, end_date, ticker))


def estimate_backfill_time(start_date: date, end_date: date, ticker: str) -> int:
    """Estimate seconds needed to backfill price data for a date range."""
    trading_days = _count_trading_days(start_date, end_date, ticker)
    return trading_days * CHECK_SECONDS_PER_DAY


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


async def _check_prices_for_range(
    db_pool: "asyncpg.Pool[asyncpg.Record]",
    ticker: str,
    start_date: date,
    end_date: date,
    on_progress: ProgressCallback | None = None,
    first_alert_times: dict[date, time] | None = None,
) -> AvailabilityResult:
    """
    Check price availability for a date range.

    Prices must be pre-loaded in DB (via IBKR or Databento).

    Args:
        db_pool: Database connection pool
        ticker: Ticker to check prices for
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

        # This attempts DB lookup and persists results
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
        source_name: Level source (e.g., "KDL", "VPL", "MA")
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
                name=source_name,  # Clean key: KDL, POC, MA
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
    max_distance = ZONE_PROXIMITY_THRESHOLD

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


def get_enabled_source_ticker_pairs(
    profile_settings: ProfileSettings,
) -> set[tuple[str, str]]:
    """Get (source, ticker) pairs for all enabled alert types.

    All alert types use the profile's position ticker.

    Args:
        profile_settings: ProfileSettings model

    Returns:
        Set of (source, ticker) tuples (e.g., {("FVGREV", "MES"), ("NWC", "MES")})
    """
    return _build_usable_alert_pairs(profile_settings, profile_settings.position.ticker)


def get_all_source_ticker_pairs(
    profile_settings: ProfileSettings,
) -> set[tuple[str, str]]:
    """Get (source, ticker) pairs for ALL known alert types, regardless of enabled status.

    Used by the alerts display endpoint to show all alerts for the profile's ticker,
    including disabled sources (which appear with a trade_skip_reason) and TTS-only
    sources (NWC).
    """
    ticker = profile_settings.position.ticker
    pairs: set[tuple[str, str]] = set()
    for source_codes in ALERT_TYPE_TO_SOURCES.values():
        for source_code in source_codes:
            pairs.add((source_code, ticker))
    for source_code in TTS_ONLY_SOURCES:
        if source_code in _HIDDEN_FROM_ALERTS_PAGE:
            continue
        pairs.add((source_code, ticker))
    return pairs


def _build_usable_alert_pairs(
    profile_settings: ProfileSettings, position_ticker: str
) -> set[tuple[str, str]]:
    """Build set of (source, ticker) pairs that are usable based on profile config.

    Args:
        profile_settings: ProfileSettings model
        position_ticker: The profile's position ticker — all alert types use this

    Returns:
        Set of (source, ticker) tuples representing usable alert combinations
    """
    from schemas.trading_profiles import BBREVAlertTypeConfig

    usable_pairs: set[tuple[str, str]] = set()

    alert_types = profile_settings.qualification.alert_types
    for alert_type_name, source_codes in ALERT_TYPE_TO_SOURCES.items():
        config = getattr(alert_types, alert_type_name, None)
        if config is not None and config.enabled:
            # BBREV: use the specific source variant from config
            if alert_type_name == "bbrev" and isinstance(config, BBREVAlertTypeConfig):
                usable_pairs.add((config.source, position_ticker))
            else:
                for source_code in source_codes:
                    usable_pairs.add((source_code, position_ticker))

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

    # Get trade alerts for the position ticker only, grouped by source
    all_alerts = await alert_repo.get_trade_alerts_grouped(start_date, end_date)
    ticker_alerts = [row for row in all_alerts if row["ticker"] == ticker]

    # Filter to only sources enabled in the profile
    if usable_pairs:
        usable_sources = {source for source, _ in usable_pairs}
        relevant_alerts = [row for row in ticker_alerts if row["source"] in usable_sources]
    else:
        relevant_alerts = ticker_alerts

    matching_alerts = sum(row["count"] for row in relevant_alerts)

    # Count days with at least one usable alert (for coverage calculation)
    if usable_pairs:
        days_with_alerts = await alert_repo.count_days_with_usable_alerts(
            start_date, end_date, usable_pairs
        )
    else:
        days_with_alerts = await alert_repo.count_days_with_alerts(
            ticker, None, start_date, end_date
        )

    # Build details: show every enabled source with its count (even if zero)
    # Build a lookup from source -> count from the DB results
    source_counts: dict[str, int] = {}
    for row in ticker_alerts:
        source_counts[row["source"]] = source_counts.get(row["source"], 0) + row["count"]

    # Build comma-delimited source: count list for enabled types
    if usable_pairs:
        sorted_sources = sorted({source for source, _ in usable_pairs})
        source_parts = [f"{s}: {source_counts.get(s, 0)}" for s in sorted_sources]
        source_summary = ", ".join(source_parts)
    else:
        source_summary = "No alert types enabled in profile"

    # Count expected trading days (excludes weekends and holidays)
    expected_days = _count_trading_days(start_date, end_date, ticker)

    if days_with_alerts == 0:
        status = AvailabilityStatus.MISSING
    elif days_with_alerts >= expected_days:
        status = AvailabilityStatus.OK
    else:
        status = AvailabilityStatus.PARTIAL

    coverage = (days_with_alerts / expected_days * 100) if expected_days > 0 else 0.0

    details = source_summary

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
    profile_settings: ProfileSettings,
    date_range: tuple[date, date],
    on_progress: ProgressCallback | None = None,
) -> BacktestAvailabilityReport:
    """
    Check data availability for a backtest, attempting to fill gaps.

    This function checks data availability for a backtest and attempts to fill gaps.
    The final report reflects the "best effort" state after all backfill attempts.

    Args:
        db_pool: Database connection pool
        profile_name: Name of the trading profile
        profile_settings: ProfileSettings model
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
    position_ticker = profile_settings.position.ticker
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
        est_seconds = total_price_days * CHECK_SECONDS_PER_DAY
        on_progress(
            f"Checking {len(requirements)} requirements (~{est_seconds}s)",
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

            result = await _check_prices_for_range(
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

            # Check if this is a source-based check (e.g., "KDL", "VPL", "MA")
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
    session_start_utc: datetime,
    session_end_utc: datetime,
    ticker: Optional[str] = None,
    alert_origin: Literal["backfill", "live"] = "backfill",
) -> list[TradeAlertForBacktest]:
    """
    Get trade alerts for backtesting within a session range.

    Args:
        db_pool: Database connection pool
        session_start_utc: Session start (prev day 15:00 PT as UTC)
        session_end_utc: Session end (trading date 15:00 PT as UTC)
        ticker: If set, only load alerts for this ticker
        alert_origin: Source filter (default "backfill"). See
            AlertRepository.get_trade_alerts_for_backtest for full semantics.

    Returns:
        List of trade alert dicts with stored confidence if available
    """
    alert_repo = AlertRepository(db_pool)
    return await alert_repo.get_trade_alerts_for_backtest(
        session_start_utc=session_start_utc,
        session_end_utc=session_end_utc,
        ticker=ticker,
        alert_origin=alert_origin,
    )
