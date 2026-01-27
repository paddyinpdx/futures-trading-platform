"""
Integration tests for data availability service.

Tests against the test database with seed data.
"""

from datetime import date

import pytest

from services.data_availability import (
    AvailabilityStatus,
    DataType,
    check_backtest_requirements,
    extract_requirements_from_profile,
)


class TestCheckBacktestRequirements:
    """Integration tests for full backtest availability check."""

    @pytest.mark.asyncio
    async def test_checks_price_availability(self, db_with_sample_data):
        """Should check price data availability for position ticker."""
        profile_settings = {
            "position": {"ticker": "MES1"},
            "management": {},
        }

        report = await check_backtest_requirements(
            db_pool=db_with_sample_data,
            profile_name="test-profile",
            profile_settings=profile_settings,
            date_range=(date(2025, 1, 15), date(2025, 1, 15)),
        )

        # Should have at least one result for MES1 prices
        price_results = [r for r in report.results if r.requirement.data_type == DataType.PRICES]
        assert len(price_results) >= 1

        mes1_result = next(r for r in price_results if r.requirement.ticker == "MES1")
        # Seed data has sparse 5-min interval data, so should be PARTIAL
        assert mes1_result.status == AvailabilityStatus.PARTIAL
        assert mes1_result.available > 0
        assert mes1_result.coverage_pct < 100

    @pytest.mark.asyncio
    async def test_reports_missing_ticker(self, db_with_sample_data):
        """Should report MISSING when ticker has no data."""
        profile_settings = {
            "position": {"ticker": "NONEXISTENT"},
            "management": {},
        }

        report = await check_backtest_requirements(
            db_pool=db_with_sample_data,
            profile_name="test-profile",
            profile_settings=profile_settings,
            date_range=(date(2025, 1, 15), date(2025, 1, 15)),
        )

        assert report.can_proceed is False

        price_result = report.results[0]
        assert price_result.status == AvailabilityStatus.MISSING
        assert price_result.available == 0

    @pytest.mark.asyncio
    async def test_checks_level_availability(self, db_with_sample_data):
        """Should check level data availability for EMA exit."""
        profile_settings = {
            "position": {"ticker": "SPX"},
            "management": {"exit_on_loss_of_ema": {"ema": 8, "reclaim_minutes": 10}},
        }

        report = await check_backtest_requirements(
            db_pool=db_with_sample_data,
            profile_name="test-profile",
            profile_settings=profile_settings,
            date_range=(date(2025, 1, 15), date(2025, 1, 15)),
        )

        # Should have a level requirement for 5m8EMA
        level_results = [r for r in report.results if r.requirement.data_type == DataType.LEVELS]
        assert len(level_results) == 1
        assert level_results[0].requirement.name == "5m8EMA"

    @pytest.mark.asyncio
    async def test_checks_zone_availability(self, db_with_sample_data):
        """Should check zone availability for zone-based exits."""
        profile_settings = {
            "position": {"ticker": "SPX"},
            "management": {
                "long_exit_settings": {
                    "stop_loss": {
                        "watch_ticker": "SPX",
                        "zone_type": "demand",
                        "zone_entry_points": 5,
                    }
                }
            },
        }

        report = await check_backtest_requirements(
            db_pool=db_with_sample_data,
            profile_name="test-profile",
            profile_settings=profile_settings,
            date_range=(date(2025, 1, 15), date(2025, 1, 15)),
        )

        # Should have a zone requirement
        zone_results = [r for r in report.results if r.requirement.data_type == DataType.ZONES]
        assert len(zone_results) == 1

        # Seed data has SPX zones, should find them
        assert zone_results[0].status == AvailabilityStatus.OK
        assert zone_results[0].available > 0

    @pytest.mark.asyncio
    async def test_multi_day_range(self, db_with_sample_data):
        """Should aggregate availability across multiple days."""
        profile_settings = {
            "position": {"ticker": "MES1"},
            "management": {},
        }

        # Test a range that might include weekends
        report = await check_backtest_requirements(
            db_pool=db_with_sample_data,
            profile_name="test-profile",
            profile_settings=profile_settings,
            date_range=(date(2025, 1, 13), date(2025, 1, 17)),  # Mon-Fri
        )

        price_result = next(r for r in report.results if r.requirement.ticker == "MES1")

        # Should aggregate across trading days
        # 5 weekdays × 4680 points = 23400 expected (if all trading days)
        assert price_result.expected > 4680  # More than one day

    @pytest.mark.asyncio
    async def test_summary_output(self, db_with_sample_data):
        """Summary should be human-readable."""
        profile_settings = {
            "position": {"ticker": "MES1"},
            "management": {
                "restrictions": [
                    {"type": "price", "ticker": "SPX", "operator": "above", "value": 6000}
                ],
                "exit_on_loss_of_ema": {"ema": 8},
            },
        }

        report = await check_backtest_requirements(
            db_pool=db_with_sample_data,
            profile_name="my-test-profile",
            profile_settings=profile_settings,
            date_range=(date(2025, 1, 15), date(2025, 1, 15)),
        )

        summary = report.summary

        # Should contain profile name and date range
        assert "my-test-profile" in summary
        assert "2025-01-15" in summary

        # Should have priority sections
        assert "Restrictions" in summary
        assert "Position" in summary
        assert "Exit Conditions" in summary

        # Should have a status
        assert "Status:" in summary


class TestProgressCallback:
    """Tests for progress reporting during availability check."""

    @pytest.mark.asyncio
    async def test_progress_callback_called(self, db_with_sample_data):
        """Should call progress callback during check."""
        progress_calls = []

        def on_progress(msg: str, pct: int) -> None:
            progress_calls.append((msg, pct))

        profile_settings = {
            "position": {"ticker": "MES1"},
            "management": {},
        }

        await check_backtest_requirements(
            db_pool=db_with_sample_data,
            profile_name="test-profile",
            profile_settings=profile_settings,
            date_range=(date(2025, 1, 15), date(2025, 1, 15)),
            on_progress=on_progress,
        )

        # Should have received progress updates
        assert len(progress_calls) > 0

        # First call should include time estimate
        first_msg, first_pct = progress_calls[0]
        assert "requirements" in first_msg or "Fetching" in first_msg

        # Last call should be 100%
        last_msg, last_pct = progress_calls[-1]
        assert last_pct == 100
        assert "complete" in last_msg.lower()

    @pytest.mark.asyncio
    async def test_progress_shows_ticker_being_fetched(self, db_with_sample_data):
        """Progress messages should identify which ticker is being fetched."""
        progress_calls = []

        def on_progress(msg: str, pct: int) -> None:
            progress_calls.append((msg, pct))

        profile_settings = {
            "position": {"ticker": "MES1"},
            "management": {},
        }

        await check_backtest_requirements(
            db_pool=db_with_sample_data,
            profile_name="test-profile",
            profile_settings=profile_settings,
            date_range=(date(2025, 1, 15), date(2025, 1, 15)),
            on_progress=on_progress,
        )

        # Should have a message mentioning the ticker
        ticker_messages = [msg for msg, _ in progress_calls if "MES1" in msg]
        assert len(ticker_messages) > 0


class TestExtractRequirementsIntegration:
    """Integration tests for requirement extraction with real profile structures."""

    def test_complex_profile_extraction(self):
        """Should handle a complex profile with all requirement types."""
        profile_settings = {
            "position": {"ticker": "MES1", "quantity": 2},
            "qualification": {"min_qualified_trade_alert_score": 70},
            "management": {
                "restrictions": [
                    {"type": "price", "ticker": "SPX", "operator": "above", "value": 6000},
                    {"type": "time", "operator": "after", "value": "09:30"},
                ],
                "exit_on_loss_of_ema": {"ema": 21, "reclaim_minutes": 5},
                "long_exit_settings": {
                    "take_profit": {
                        "watch_ticker": "SPX",
                        "level_name": "PrevHigh",
                        "level_offset": -2,
                    },
                    "stop_loss": {
                        "watch_ticker": "MES1",
                        "points_from_entry": -15,
                    },
                    "breakeven_trigger": {
                        "watch_ticker": "MES1",
                        "points_from_entry": 10,
                    },
                },
                "short_exit_settings": {
                    "take_profit": {
                        "watch_ticker": "SPX",
                        "zone_type": "supply",
                        "zone_entry_points": 3,
                    },
                    "stop_loss": {
                        "watch_ticker": "MNQ1",
                        "static_price": 21000,
                    },
                },
            },
        }

        requirements = extract_requirements_from_profile(profile_settings)

        # Should have multiple requirement types
        data_types = {r.data_type for r in requirements}
        assert DataType.PRICES in data_types
        assert DataType.LEVELS in data_types
        assert DataType.ZONES in data_types

        # Should have multiple tickers
        tickers = {r.ticker for r in requirements}
        assert "MES1" in tickers
        assert "SPX" in tickers
        assert "MNQ1" in tickers

        # Should have level names
        level_names = {r.name for r in requirements if r.name}
        assert "5m21EMA" in level_names
        assert "PrevHigh" in level_names
