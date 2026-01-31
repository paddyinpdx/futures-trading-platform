"""
Unit tests for data availability service.
"""

import copy
from datetime import date

import pytest

from services.data_availability import (
    AvailabilityResult,
    AvailabilityStatus,
    BacktestAvailabilityReport,
    DataRequirement,
    DataType,
    Priority,
    extract_requirements_from_profile,
)


# =============================================================================
# Fixtures
# =============================================================================


def _make_base_profile_settings():
    """Create a fresh copy of base profile settings."""
    return {
        "position": {
            "ticker": "MES1",
            "quantity": 1,
        },
        "qualification": {
            "min_qualified_trade_alert_score": 65,
        },
        "management": {
            "max_open_trades": 3,
            "exit_settings": {
                "stop_loss": {
                    "watch_ticker": "MES1",
                    "points_from_entry": -10,
                    "zone_above": 2.0,
                    "zone_below": 2.0,
                },
            },
        },
    }


@pytest.fixture
def base_profile_settings():
    """Minimal valid profile settings with all required fields (fresh copy each test)."""
    return copy.deepcopy(_make_base_profile_settings())


class TestExtractRequirementsFromProfile:
    """Tests for extracting data requirements from a profile."""

    def test_extracts_position_ticker(self, base_profile_settings):
        """Should always extract position ticker as a price requirement."""
        requirements = extract_requirements_from_profile(base_profile_settings)

        price_reqs = [r for r in requirements if r.data_type == DataType.PRICES]
        assert len(price_reqs) >= 1
        assert any(r.ticker == "MES1" for r in price_reqs)

    def test_position_ticker_has_prices_requirement(self, base_profile_settings):
        """Position ticker should have a PRICES requirement."""
        requirements = extract_requirements_from_profile(base_profile_settings)

        # Find the PRICES requirement for position ticker
        # Note: When exit_settings shares the same ticker, it may have different source
        price_reqs = [
            r for r in requirements if r.ticker == "MES1" and r.data_type == DataType.PRICES
        ]
        assert len(price_reqs) >= 1

    def test_restrictions_not_extracted_for_prices(self, base_profile_settings):
        """Restrictions should NOT add price requirements - only position ticker matters."""
        base_profile_settings["management"]["restrictions"] = [
            {"type": "price", "ticker": "SPX", "operator": "above", "value": 6000},
            {"type": "time", "operator": "after", "value": "09:30"},  # No ticker
        ]

        requirements = extract_requirements_from_profile(base_profile_settings)

        # SPX should NOT be added as a price requirement (we only check position ticker)
        spx_price_req = next(
            (r for r in requirements if r.ticker == "SPX" and r.data_type == DataType.PRICES), None
        )
        assert spx_price_req is None

    def test_extracts_ema_exit_as_level(self, base_profile_settings):
        """Should extract legacy EMA exit as a level requirement."""
        base_profile_settings["management"]["exit_on_loss_of_ema"] = {
            "ema": 8,
            "reclaim_minutes": 10,
        }

        requirements = extract_requirements_from_profile(base_profile_settings)

        level_reqs = [r for r in requirements if r.data_type == DataType.LEVELS]
        # Check that the EMA exit level is present (other qualification levels may also be extracted)
        ema_req = next((r for r in level_reqs if r.name == "5m8EMA"), None)
        assert ema_req is not None, "5m8EMA level requirement should be extracted"
        assert ema_req.ticker == "MES1"
        assert ema_req.priority == Priority.EXIT_CONDITIONS

    def test_extracts_exit_condition_with_level(self, base_profile_settings):
        """Should extract exit conditions that reference levels."""
        base_profile_settings["management"]["long_exit_settings"] = {
            "take_profit": {
                "watch_ticker": "SPX",
                "level_name": "PrevHigh",
            }
        }

        requirements = extract_requirements_from_profile(base_profile_settings)

        level_reqs = [r for r in requirements if r.data_type == DataType.LEVELS]
        assert any(r.ticker == "SPX" and r.name == "PrevHigh" for r in level_reqs)

    def test_extracts_exit_condition_with_zone(self, base_profile_settings):
        """Should extract exit conditions that reference zones."""
        base_profile_settings["management"]["short_exit_settings"] = {
            "stop_loss": {
                "watch_ticker": "SPX",
                "zone_type": "supply",
                "zone_entry_points": 5,
            }
        }

        requirements = extract_requirements_from_profile(base_profile_settings)

        zone_reqs = [r for r in requirements if r.data_type == DataType.ZONES]
        # Check that the exit condition zone is present (qualification zones may also be extracted)
        spx_zone_req = next((r for r in zone_reqs if r.ticker == "SPX"), None)
        assert spx_zone_req is not None, "SPX zone requirement should be extracted"

    def test_exit_static_price_does_not_add_price_requirement(self, base_profile_settings):
        """Static price exits should NOT add separate price requirements."""
        base_profile_settings["management"]["long_exit_settings"] = {
            "stop_loss": {
                "watch_ticker": "MNQ1",
                "static_price": 6000.0,
            }
        }

        requirements = extract_requirements_from_profile(base_profile_settings)

        # Only MES1 (position ticker) should have a price requirement
        price_reqs = [r for r in requirements if r.data_type == DataType.PRICES]
        assert len(price_reqs) == 1
        assert price_reqs[0].ticker == "MES1"
        assert not any(r.ticker == "MNQ1" for r in price_reqs)

    def test_deduplicates_requirements(self, base_profile_settings):
        """Should not duplicate requirements for the same ticker/type/name."""
        base_profile_settings["management"]["restrictions"] = [
            {"type": "price", "ticker": "MES1", "operator": "above", "value": 6000},
        ]

        requirements = extract_requirements_from_profile(base_profile_settings)

        # MES1 prices should only appear once even though it's both position and restriction
        mes1_price_reqs = [
            r for r in requirements if r.ticker == "MES1" and r.data_type == DataType.PRICES
        ]
        assert len(mes1_price_reqs) == 1

    def test_priority_order_in_extraction(self, base_profile_settings):
        """Requirements should be in priority order: trade_alerts, position, exit conditions."""
        base_profile_settings["management"]["exit_on_loss_of_ema"] = {"ema": 8}

        requirements = extract_requirements_from_profile(base_profile_settings)

        # First should be trade alerts (MES1) - highest priority
        assert requirements[0].ticker == "MES1"
        assert requirements[0].data_type == DataType.TRADE_ALERTS
        assert requirements[0].priority == Priority.TRADE_ALERTS

        # Second should be position ticker prices
        assert requirements[1].ticker == "MES1"
        assert requirements[1].data_type == DataType.PRICES
        assert requirements[1].priority == Priority.POSITION

        # EMA exit condition should be present
        ema_reqs = [r for r in requirements if "ema" in r.source.lower()]
        assert len(ema_reqs) >= 1


class TestBacktestAvailabilityReport:
    """Tests for the availability report."""

    def test_can_proceed_when_prices_available(self):
        """Should allow proceeding when price data exists."""
        report = BacktestAvailabilityReport(
            profile_name="test",
            date_range=(date(2025, 1, 15), date(2025, 1, 15)),
            results=[
                AvailabilityResult(
                    requirement=DataRequirement(
                        data_type=DataType.TRADE_ALERTS,
                        ticker="MES1",
                        priority=Priority.TRADE_ALERTS,
                    ),
                    status=AvailabilityStatus.OK,
                    available=1,
                    expected=1,
                ),
                AvailabilityResult(
                    requirement=DataRequirement(
                        data_type=DataType.PRICES,
                        ticker="MES1",
                        priority=Priority.POSITION,
                    ),
                    status=AvailabilityStatus.OK,
                    available=4680,
                    expected=4680,
                ),
            ],
        )

        assert report.can_proceed is True

    def test_cannot_proceed_when_prices_missing(self):
        """Should not allow proceeding when price data is missing."""
        report = BacktestAvailabilityReport(
            profile_name="test",
            date_range=(date(2025, 1, 15), date(2025, 1, 15)),
            results=[
                AvailabilityResult(
                    requirement=DataRequirement(
                        data_type=DataType.PRICES,
                        ticker="MES1",
                        priority=Priority.POSITION,
                    ),
                    status=AvailabilityStatus.MISSING,
                    available=0,
                    expected=4680,
                )
            ],
        )

        assert report.can_proceed is False

    def test_can_proceed_with_partial_prices(self):
        """Should allow proceeding with partial price data."""
        report = BacktestAvailabilityReport(
            profile_name="test",
            date_range=(date(2025, 1, 15), date(2025, 1, 15)),
            results=[
                AvailabilityResult(
                    requirement=DataRequirement(
                        data_type=DataType.TRADE_ALERTS,
                        ticker="MES1",
                        priority=Priority.TRADE_ALERTS,
                    ),
                    status=AvailabilityStatus.OK,
                    available=1,
                    expected=1,
                ),
                AvailabilityResult(
                    requirement=DataRequirement(
                        data_type=DataType.PRICES,
                        ticker="MES1",
                        priority=Priority.POSITION,
                    ),
                    status=AvailabilityStatus.PARTIAL,
                    available=1000,
                    expected=4680,
                ),
            ],
        )

        assert report.can_proceed is True
        assert report.has_gaps is True

    def test_has_gaps_detects_partial(self):
        """has_gaps should be True when any result is partial."""
        report = BacktestAvailabilityReport(
            profile_name="test",
            date_range=(date(2025, 1, 15), date(2025, 1, 15)),
            results=[
                AvailabilityResult(
                    requirement=DataRequirement(
                        data_type=DataType.PRICES,
                        ticker="MES1",
                        priority=Priority.POSITION,
                    ),
                    status=AvailabilityStatus.OK,
                ),
                AvailabilityResult(
                    requirement=DataRequirement(
                        data_type=DataType.LEVELS,
                        ticker="MES1",
                        name="5m8EMA",
                        priority=Priority.EXIT_CONDITIONS,
                    ),
                    status=AvailabilityStatus.PARTIAL,
                ),
            ],
        )

        assert report.has_gaps is True

    def test_summary_groups_by_priority(self):
        """Summary should show results grouped by priority."""
        report = BacktestAvailabilityReport(
            profile_name="test-profile",
            date_range=(date(2025, 1, 15), date(2025, 1, 16)),
            results=[
                AvailabilityResult(
                    requirement=DataRequirement(
                        data_type=DataType.TRADE_ALERTS,
                        ticker="MES1",
                        priority=Priority.TRADE_ALERTS,
                    ),
                    status=AvailabilityStatus.OK,
                    available=3,
                    expected=2,
                ),
                AvailabilityResult(
                    requirement=DataRequirement(
                        data_type=DataType.PRICES,
                        ticker="MES1",
                        priority=Priority.POSITION,
                    ),
                    status=AvailabilityStatus.PARTIAL,
                    coverage_pct=75.0,
                    missing=1000,
                ),
                AvailabilityResult(
                    requirement=DataRequirement(
                        data_type=DataType.LEVELS,
                        ticker="MES1",
                        name="5m8EMA",
                        priority=Priority.EXIT_CONDITIONS,
                    ),
                    status=AvailabilityStatus.MISSING,
                ),
            ],
        )

        summary = report.summary

        # Check priority sections appear in order
        trade_alerts_idx = summary.find("Trade Alerts")
        position_idx = summary.find("Position")
        exit_idx = summary.find("Exit Conditions")

        assert trade_alerts_idx < position_idx < exit_idx

        # Check statuses are shown
        assert "[OK]" in summary
        assert "[PARTIAL]" in summary
        assert "[MISSING]" in summary

        # Check final status
        assert "CAN PROCEED (with gaps)" in summary


class TestPriority:
    """Tests for priority labels."""

    def test_label_trade_alerts(self):
        assert Priority.label(Priority.TRADE_ALERTS) == "Trade Alerts"

    def test_label_position(self):
        assert Priority.label(Priority.POSITION) == "Position"

    def test_label_exit_conditions(self):
        assert Priority.label(Priority.EXIT_CONDITIONS) == "Exit Conditions"

    def test_label_unknown(self):
        assert Priority.label(99) == "Other"


class TestWompWompMessage:
    """Tests for the failure message when data is unavailable."""

    def test_womp_womp_shown_when_cannot_proceed(self):
        """Should show womp womp message when price data is missing."""
        report = BacktestAvailabilityReport(
            profile_name="test",
            date_range=(date(2025, 1, 15), date(2025, 1, 15)),
            results=[
                AvailabilityResult(
                    requirement=DataRequirement(
                        data_type=DataType.PRICES,
                        ticker="BADTICKER",
                        priority=Priority.POSITION,
                    ),
                    status=AvailabilityStatus.MISSING,
                    available=0,
                    expected=4680,
                )
            ],
        )

        summary = report.summary

        assert "Womp womp" in summary
        assert "BADTICKER" in summary
        assert "CANNOT PROCEED" in summary

    def test_no_womp_womp_when_can_proceed(self):
        """Should not show womp womp when data is available."""
        report = BacktestAvailabilityReport(
            profile_name="test",
            date_range=(date(2025, 1, 15), date(2025, 1, 15)),
            results=[
                AvailabilityResult(
                    requirement=DataRequirement(
                        data_type=DataType.TRADE_ALERTS,
                        ticker="MES1",
                        priority=Priority.TRADE_ALERTS,
                    ),
                    status=AvailabilityStatus.OK,
                    available=3,
                    expected=1,
                ),
                AvailabilityResult(
                    requirement=DataRequirement(
                        data_type=DataType.PRICES,
                        ticker="MES1",
                        priority=Priority.POSITION,
                    ),
                    status=AvailabilityStatus.OK,
                    available=4680,
                    expected=4680,
                ),
            ],
        )

        summary = report.summary

        assert "Womp womp" not in summary
        assert "READY" in summary

    def test_gap_note_when_partial(self):
        """Should show gap note when proceeding with partial data."""
        report = BacktestAvailabilityReport(
            profile_name="test",
            date_range=(date(2025, 1, 15), date(2025, 1, 15)),
            results=[
                AvailabilityResult(
                    requirement=DataRequirement(
                        data_type=DataType.TRADE_ALERTS,
                        ticker="MES1",
                        priority=Priority.TRADE_ALERTS,
                    ),
                    status=AvailabilityStatus.OK,
                    available=3,
                    expected=1,
                ),
                AvailabilityResult(
                    requirement=DataRequirement(
                        data_type=DataType.PRICES,
                        ticker="MES1",
                        priority=Priority.POSITION,
                    ),
                    status=AvailabilityStatus.PARTIAL,
                    available=1000,
                    expected=4680,
                    coverage_pct=21.4,
                    missing=3680,
                ),
            ],
        )

        summary = report.summary

        assert "CAN PROCEED (with gaps)" in summary
        assert "gaps remain after backfill" in summary
        assert "Womp womp" not in summary


class TestBuildUsableAlertPairs:
    """Tests for _build_usable_alert_pairs helper function."""

    def test_default_config_returns_all_enabled_types(self, base_profile_settings):
        """Default config should enable REV, REVM, and MAC for position ticker."""
        from services.data_availability import _build_usable_alert_pairs

        pairs = _build_usable_alert_pairs(base_profile_settings, "MES1")

        # Default: reversals (REV + REVM), death_cross, golden_cross enabled; orb disabled
        assert ("REV", "MES1") in pairs
        assert ("REVM", "MES1") in pairs  # REVM is also enabled when reversals enabled
        assert ("MAC", "MES1") in pairs
        assert ("ORB", "MES1") not in pairs

    def test_boolean_format_backward_compatibility(self, base_profile_settings):
        """Old boolean format should work correctly."""
        from services.data_availability import _build_usable_alert_pairs

        base_profile_settings["qualification"]["alert_types"] = {
            "reversals": True,
            "death_cross": False,
            "golden_cross": False,
            "orb": False,
        }
        pairs = _build_usable_alert_pairs(base_profile_settings, "SPX")

        assert ("REV", "SPX") in pairs
        assert ("REVM", "SPX") in pairs  # REVM is also enabled when reversals enabled
        assert ("MAC", "SPX") not in pairs  # Both death_cross and golden_cross disabled
        assert ("ORB", "SPX") not in pairs

    def test_new_object_format_with_custom_ticker(self, base_profile_settings):
        """New object format should use trade_alert_ticker."""
        from services.data_availability import _build_usable_alert_pairs

        base_profile_settings["qualification"]["alert_types"] = {
            "reversals": {"enabled": True, "trade_alert_ticker": "SPX"},
            "death_cross": {"enabled": True, "trade_alert_ticker": "MES1"},
            "golden_cross": {"enabled": True, "trade_alert_ticker": "MES1"},
        }
        pairs = _build_usable_alert_pairs(base_profile_settings, "MES1")

        # Reversals (REV + REVM) configured for SPX
        assert ("REV", "SPX") in pairs
        assert ("REVM", "SPX") in pairs
        assert ("REV", "MES1") not in pairs
        assert ("REVM", "MES1") not in pairs

        # MAC configured for MES1
        assert ("MAC", "MES1") in pairs
        assert ("MAC", "SPX") not in pairs

    def test_null_trade_alert_ticker_falls_back_to_position(self, base_profile_settings):
        """When trade_alert_ticker is null, should use position ticker."""
        from services.data_availability import _build_usable_alert_pairs

        base_profile_settings["qualification"]["alert_types"] = {
            "reversals": {"enabled": True, "trade_alert_ticker": None},
        }
        pairs = _build_usable_alert_pairs(base_profile_settings, "MES1")

        assert ("REV", "MES1") in pairs
        assert ("REVM", "MES1") in pairs

    def test_disabled_alert_type_not_in_pairs(self, base_profile_settings):
        """Disabled alert types should not appear in usable pairs."""
        from services.data_availability import _build_usable_alert_pairs

        base_profile_settings["qualification"]["alert_types"] = {
            "reversals": {"enabled": False, "trade_alert_ticker": "SPX"},
        }
        pairs = _build_usable_alert_pairs(base_profile_settings, "MES1")

        assert ("REV", "SPX") not in pairs
        assert ("REV", "MES1") not in pairs
        assert ("REVM", "SPX") not in pairs
        assert ("REVM", "MES1") not in pairs

    def test_mixed_tickers_for_different_alert_types(self, base_profile_settings):
        """Different alert types can have different tickers."""
        from services.data_availability import _build_usable_alert_pairs

        base_profile_settings["qualification"]["alert_types"] = {
            "reversals": {"enabled": True, "trade_alert_ticker": "SPX"},
            "death_cross": {"enabled": True, "trade_alert_ticker": "MES1"},
            "golden_cross": {"enabled": True, "trade_alert_ticker": "MES1"},
            "orb": {"enabled": True, "trade_alert_ticker": "SPX"},
        }
        pairs = _build_usable_alert_pairs(base_profile_settings, "MES1")

        assert ("REV", "SPX") in pairs
        assert ("REVM", "SPX") in pairs  # REVM is also enabled when reversals enabled
        assert ("MAC", "MES1") in pairs
        assert ("ORB", "SPX") in pairs
        assert ("FVGREV", "MES1") in pairs  # FVGREV uses position ticker
        # REV, REVM, MAC, ORB, FVGREV (MAC appears once for both death/golden)
        assert len(pairs) == 5
