"""
Integration tests for the data availability service.

Tests against the test database with seed data (``db_with_sample_data``).

Price coverage was removed from the data-availability check on 2026-02-08 —
gaps are now detected during backtest event replay and reported post-run. So
``check_backtest_requirements`` produces TRADE_ALERTS, LEVELS (by source), and
ZONES requirements but never PRICES, and trade alerts are the only hard gate on
``can_proceed``. These tests pin that contract.
"""

from datetime import date
from typing import Any

import pytest

from schemas.trading_profiles import ProfileSettings
from services.data_availability import (
    AvailabilityStatus,
    DataType,
    check_backtest_requirements,
    extract_requirements_from_profile,
)

# A trading Wednesday with MES prices + SPX levels/zones in the seed fixture.
DA_DATE = date(2025, 1, 15)
# A timestamp inside the 2025-01-15 trading session (prev-day 15:00 PT →
# 2025-01-15 15:00 PT). Used as an inline SQL literal when seeding session data.
IN_SESSION_UTC = "2025-01-15 16:00:00+00"

# Level source acronyms produced by extract_requirements_from_profile.
LEVEL_SOURCE_NAMES = {"KDL", "VPL", "RVW", "MA", "2DVW"}


def _deep_merge(base: dict[str, Any], overrides: dict[str, Any]) -> None:
    for key, value in overrides.items():
        if key in base and isinstance(base[key], dict) and isinstance(value, dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value


def _make_profile(overrides: dict[str, Any] | None = None) -> ProfileSettings:
    """Build a valid MES ProfileSettings, with optional deep-merged overrides."""
    base: dict[str, Any] = {
        "position": {"ticker": "MES", "quantity": 1},
        "qualification": {},
        "management": {
            "max_open_contracts_rth": 3,
            "exit_settings": {"stop_loss": {"initial": 10.0}},
        },
    }
    if overrides:
        _deep_merge(base, overrides)
    return ProfileSettings.model_validate(base)


class TestCheckBacktestRequirements:
    """Full backtest availability check against the test DB."""

    @pytest.mark.asyncio
    async def test_produces_alert_level_zone_requirements_not_prices(self, db_with_sample_data):
        """Requirements cover trade alerts, levels-by-source, and zones — never prices."""
        report = await check_backtest_requirements(
            db_pool=db_with_sample_data,
            profile_name="test-profile",
            profile_settings=_make_profile(),
            date_range=(DA_DATE, DA_DATE),
        )

        types = {r.requirement.data_type for r in report.results}
        assert DataType.TRADE_ALERTS in types
        assert DataType.LEVELS in types
        assert DataType.ZONES in types
        assert DataType.PRICES not in types  # prices removed from DA check 2026-02-08

        # Levels are reported per source acronym, not per individual level name.
        level_names = {
            r.requirement.name for r in report.results if r.requirement.data_type == DataType.LEVELS
        }
        assert level_names == LEVEL_SOURCE_NAMES

    @pytest.mark.asyncio
    async def test_missing_trade_alerts_blocks_proceed(self, db_with_sample_data):
        """No trade alerts for the position ticker → MISSING and cannot proceed."""
        report = await check_backtest_requirements(
            db_pool=db_with_sample_data,
            profile_name="test-profile",
            profile_settings=_make_profile(),  # MES — seed has no MES trade alerts
            date_range=(DA_DATE, DA_DATE),
        )

        alert_result = next(
            r for r in report.results if r.requirement.data_type == DataType.TRADE_ALERTS
        )
        assert alert_result.status == AvailabilityStatus.MISSING
        assert alert_result.available == 0
        assert report.can_proceed is False

    @pytest.mark.asyncio
    async def test_trade_alerts_present_allows_proceed(self, db_with_sample_data):
        """A usable FVGREV alert inside the session → trade alerts OK and can proceed."""
        await db_with_sample_data.execute(
            f"""
            INSERT INTO trade_alerts (ticker, source, bias, price, tv_alert_message, created_at)
            VALUES ('MES', 'FVGREV', 'bullish', 6000.00,
                    'FVGREV|MES|bullish|6000.00', '{IN_SESSION_UTC}')
            """
        )

        report = await check_backtest_requirements(
            db_pool=db_with_sample_data,
            profile_name="test-profile",
            profile_settings=_make_profile(),
            date_range=(DA_DATE, DA_DATE),
        )

        alert_result = next(
            r for r in report.results if r.requirement.data_type == DataType.TRADE_ALERTS
        )
        assert alert_result.status == AvailabilityStatus.OK
        assert alert_result.available == 1
        assert report.can_proceed is True

    @pytest.mark.asyncio
    async def test_levels_by_source_status(self, db_with_sample_data):
        """A source with all its levels present is OK; a source with none is MISSING."""
        kdl_names = (
            "prior_rth_high",
            "prior_rth_low",
            "settlement",
            "on_high",
            "on_low",
            "prior_halfback",
        )
        values = ", ".join(
            f"('MES', '{name}', '{name}', 6000.00, 'KDL', '{IN_SESSION_UTC}')" for name in kdl_names
        )
        await db_with_sample_data.execute(
            f"""
            INSERT INTO levels (ticker, name, display_name, price, source, created_at)
            VALUES {values}
            """
        )

        report = await check_backtest_requirements(
            db_pool=db_with_sample_data,
            profile_name="test-profile",
            profile_settings=_make_profile(),
            date_range=(DA_DATE, DA_DATE),
        )

        by_source = {
            r.requirement.name: r
            for r in report.results
            if r.requirement.data_type == DataType.LEVELS
        }
        assert by_source["KDL"].status == AvailabilityStatus.OK
        assert by_source["KDL"].available == 6
        # No MES MA levels were seeded.
        assert by_source["MA"].status == AvailabilityStatus.MISSING

    @pytest.mark.asyncio
    async def test_multi_day_range_aggregates_trading_days(self, db_with_sample_data):
        """Trade-alert expected count reflects multiple trading days across a range."""
        report = await check_backtest_requirements(
            db_pool=db_with_sample_data,
            profile_name="test-profile",
            profile_settings=_make_profile(),
            date_range=(date(2025, 1, 13), date(2025, 1, 17)),  # Mon-Fri
        )

        alert_result = next(
            r for r in report.results if r.requirement.data_type == DataType.TRADE_ALERTS
        )
        assert alert_result.expected > 1  # aggregated across the week's trading days

    @pytest.mark.asyncio
    async def test_summary_output(self, db_with_sample_data):
        """Summary is human-readable: profile name, date range, status, priority sections."""
        report = await check_backtest_requirements(
            db_pool=db_with_sample_data,
            profile_name="my-test-profile",
            profile_settings=_make_profile(),
            date_range=(DA_DATE, DA_DATE),
        )

        summary = report.summary

        assert "my-test-profile" in summary
        assert "2025-01-15" in summary
        assert "Status:" in summary

        # Priority sections present (no "Position"/prices section anymore).
        assert "Trade Alerts" in summary
        assert "Exit Conditions" in summary


class TestProgressCallback:
    """Progress reporting during availability check."""

    @pytest.mark.asyncio
    async def test_progress_callback_reaches_complete(self, db_with_sample_data):
        """The check reports a final 100% 'complete' progress update."""
        progress_calls: list[tuple[str, int]] = []

        def on_progress(msg: str, pct: int) -> None:
            progress_calls.append((msg, pct))

        await check_backtest_requirements(
            db_pool=db_with_sample_data,
            profile_name="test-profile",
            profile_settings=_make_profile(),
            date_range=(DA_DATE, DA_DATE),
            on_progress=on_progress,
        )

        assert progress_calls, "progress callback should fire at least once"
        last_msg, last_pct = progress_calls[-1]
        assert last_pct == 100
        assert "complete" in last_msg.lower()


class TestExtractRequirementsIntegration:
    """Requirement extraction with a fully-populated, validated profile."""

    def test_complex_profile_extraction(self):
        """A complete profile yields alert/level/zone requirements for its ticker only."""
        profile = _make_profile(
            {
                "position": {"quantity": 2},
                "management": {"exit_settings": {"stop_loss": {"initial": 15.0}}},
            }
        )

        requirements = extract_requirements_from_profile(profile)

        data_types = {r.data_type for r in requirements}
        assert DataType.TRADE_ALERTS in data_types
        assert DataType.LEVELS in data_types
        assert DataType.ZONES in data_types
        assert DataType.PRICES not in data_types  # prices removed from DA check 2026-02-08

        # Only the position ticker is referenced (no cross-ticker requirements).
        assert {r.ticker for r in requirements} == {"MES"}

        # Levels are extracted per source acronym, not per individual level name.
        level_names = {r.name for r in requirements if r.data_type == DataType.LEVELS}
        assert level_names == LEVEL_SOURCE_NAMES
