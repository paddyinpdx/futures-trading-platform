"""
Unit tests for data availability service.
"""

from datetime import date
from typing import Any

import pytest

from schemas.trading_profiles import ProfileSettings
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


def _make_base_profile_dict() -> dict[str, Any]:
    """Create base profile settings as a dict for modification before validation."""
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
                "stop_loss_points": 10.0,
            },
        },
    }


def _make_profile(overrides: dict[str, Any] | None = None) -> ProfileSettings:
    """Create a ProfileSettings with optional overrides (deep-merged)."""
    base = _make_base_profile_dict()
    if overrides:
        _deep_merge(base, overrides)
    return ProfileSettings.model_validate(base)


def _deep_merge(base: dict[str, Any], overrides: dict[str, Any]) -> None:
    """Deep merge overrides into base dict (modifies base in place)."""
    for key, value in overrides.items():
        if key in base and isinstance(base[key], dict) and isinstance(value, dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value


@pytest.fixture
def base_profile_settings() -> ProfileSettings:
    """Minimal valid profile settings (fresh copy each test)."""
    return _make_profile()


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

    def test_restrictions_not_extracted_for_prices(self):
        """Restrictions should NOT add price requirements - only position ticker matters."""
        # NOTE: restrictions field is deprecated and not used by ProfileSettings
        # This test now just verifies that a different ticker in exit settings
        # doesn't create additional price requirements
        profile = _make_profile()
        requirements = extract_requirements_from_profile(profile)

        # SPX should NOT be added as a price requirement (we only check position ticker)
        spx_price_req = next(
            (r for r in requirements if r.ticker == "SPX" and r.data_type == DataType.PRICES), None
        )
        assert spx_price_req is None

    def test_extracts_ema_exit_as_level(self):
        """Should extract EMA exit as a level requirement."""
        # Use the modern exit_settings.ema_exit structure
        profile = _make_profile(
            {
                "management": {
                    "exit_settings": {
                        "stop_loss_points": 10.0,
                        "ema_exit": {
                            "enabled": True,
                            "timeframe": "5m",
                            "period": 8,
                            "reclaim_minutes": 10,
                            "loss_buffer_points": 3.0,
                        },
                    },
                },
            }
        )

        requirements = extract_requirements_from_profile(profile)

        level_reqs = [r for r in requirements if r.data_type == DataType.LEVELS]
        # Check that the EMA exit level is present (other qualification levels may also be extracted)
        ema_req = next((r for r in level_reqs if r.name == "5m8EMA"), None)
        assert ema_req is not None, "5m8EMA level requirement should be extracted"
        assert ema_req.ticker == "MES1"
        assert ema_req.priority == Priority.EXIT_CONDITIONS

    # NOTE: Tests for ExitCondition-based level/zone extraction removed.
    # stop_loss_points is now a simple positive float (points against trade).
    # Level-based and zone-based exit conditions no longer exist.

    def test_deduplicates_requirements(self, base_profile_settings):
        """Should not duplicate requirements for the same ticker/type/name."""
        # NOTE: restrictions field is deprecated; this test just verifies deduplication
        requirements = extract_requirements_from_profile(base_profile_settings)

        # MES1 prices should only appear once
        mes1_price_reqs = [
            r for r in requirements if r.ticker == "MES1" and r.data_type == DataType.PRICES
        ]
        assert len(mes1_price_reqs) == 1

    def test_priority_order_in_extraction(self):
        """Requirements should be in priority order: trade_alerts, position, exit conditions."""
        # Use the modern exit_settings.ema_exit structure
        profile = _make_profile(
            {
                "management": {
                    "exit_settings": {
                        "stop_loss_points": 10.0,
                        "ema_exit": {
                            "enabled": True,
                            "timeframe": "5m",
                            "period": 8,
                        },
                    },
                },
            }
        )

        requirements = extract_requirements_from_profile(profile)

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

        assert "Missing required price data" in summary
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
        assert "Some data gaps exist" in summary


class TestBuildUsableAlertPairs:
    """Tests for _build_usable_alert_pairs helper function."""

    def test_default_config_returns_all_enabled_types(self, base_profile_settings):
        """Default config should enable only reversals (REV + REVM) for position ticker."""
        from services.data_availability import _build_usable_alert_pairs

        pairs = _build_usable_alert_pairs(base_profile_settings, "MES1")

        # Default: only reversals (REV + REVM) enabled; others disabled by default
        assert ("REV", "MES1") in pairs
        assert ("REVM", "MES1") in pairs  # REVM is also enabled when reversals enabled
        # death_cross, golden_cross, orb, etc. are disabled by default
        assert ("MAC", "MES1") not in pairs
        assert ("ORB", "MES1") not in pairs

    def test_boolean_format_backward_compatibility(self):
        """Old boolean format should work correctly (Pydantic coerces to objects)."""
        from services.data_availability import _build_usable_alert_pairs

        # Create profile with explicit reversals enabled, others disabled
        profile = _make_profile(
            {
                "qualification": {
                    "alert_types": {
                        "reversals": {"enabled": True},
                        "death_cross": {"enabled": False},
                        "golden_cross": {"enabled": False},
                        "orb": {"enabled": False},
                    },
                },
            }
        )
        pairs = _build_usable_alert_pairs(profile, "SPX")

        assert ("REV", "SPX") in pairs
        assert ("REVM", "SPX") in pairs  # REVM is also enabled when reversals enabled
        assert ("MAC", "SPX") not in pairs  # Both death_cross and golden_cross disabled
        assert ("ORB", "SPX") not in pairs

    def test_new_object_format_with_custom_ticker(self):
        """New object format should use trade_alert_ticker."""
        from services.data_availability import _build_usable_alert_pairs

        profile = _make_profile(
            {
                "qualification": {
                    "alert_types": {
                        "reversals": {"enabled": True, "trade_alert_ticker": "SPX"},
                        "death_cross": {"enabled": True, "trade_alert_ticker": "MES1"},
                        "golden_cross": {"enabled": True, "trade_alert_ticker": "MES1"},
                    },
                },
            }
        )
        pairs = _build_usable_alert_pairs(profile, "MES1")

        # Reversals (REV + REVM) configured for SPX
        assert ("REV", "SPX") in pairs
        assert ("REVM", "SPX") in pairs
        assert ("REV", "MES1") not in pairs
        assert ("REVM", "MES1") not in pairs

        # MAC configured for MES1
        assert ("MAC", "MES1") in pairs
        assert ("MAC", "SPX") not in pairs

    def test_null_trade_alert_ticker_falls_back_to_position(self):
        """When trade_alert_ticker is null, should use position ticker."""
        from services.data_availability import _build_usable_alert_pairs

        profile = _make_profile(
            {
                "qualification": {
                    "alert_types": {
                        "reversals": {"enabled": True, "trade_alert_ticker": None},
                    },
                },
            }
        )
        pairs = _build_usable_alert_pairs(profile, "MES1")

        assert ("REV", "MES1") in pairs
        assert ("REVM", "MES1") in pairs

    def test_disabled_alert_type_not_in_pairs(self):
        """Disabled alert types should not appear in usable pairs."""
        from services.data_availability import _build_usable_alert_pairs

        # Must have at least one alert type enabled per Pydantic validation
        profile = _make_profile(
            {
                "qualification": {
                    "alert_types": {
                        "reversals": {"enabled": False, "trade_alert_ticker": "SPX"},
                        "death_cross": {
                            "enabled": True,
                            "trade_alert_ticker": "MES1",
                        },  # Enable one type
                    },
                },
            }
        )
        pairs = _build_usable_alert_pairs(profile, "MES1")

        # Reversals should not be in pairs since disabled
        assert ("REV", "SPX") not in pairs
        assert ("REV", "MES1") not in pairs
        assert ("REVM", "SPX") not in pairs
        assert ("REVM", "MES1") not in pairs
        # death_cross should be in pairs
        assert ("MAC", "MES1") in pairs

    def test_mixed_tickers_for_different_alert_types(self):
        """Different alert types can have different tickers."""
        from services.data_availability import _build_usable_alert_pairs

        profile = _make_profile(
            {
                "qualification": {
                    "alert_types": {
                        "reversals": {"enabled": True, "trade_alert_ticker": "SPX"},
                        "death_cross": {"enabled": True, "trade_alert_ticker": "MES1"},
                        "golden_cross": {"enabled": True, "trade_alert_ticker": "MES1"},
                        "orb": {"enabled": True, "trade_alert_ticker": "SPX"},
                        "fvg_reversal": {"enabled": True, "trade_alert_ticker": "MES1"},
                    },
                },
            }
        )
        pairs = _build_usable_alert_pairs(profile, "MES1")

        assert ("REV", "SPX") in pairs
        assert ("REVM", "SPX") in pairs  # REVM is also enabled when reversals enabled
        assert ("MAC", "MES1") in pairs
        assert ("ORB", "SPX") in pairs
        assert ("FVGREV", "MES1") in pairs  # FVGREV now explicitly enabled
        # REV, REVM, MAC, ORB, FVGREV (MAC appears once for both death/golden)
        assert len(pairs) == 5


class TestGetEnabledSourceTickerPairs:
    """Tests for get_enabled_source_ticker_pairs() public function.

    This function wraps _build_usable_alert_pairs(), using profile_settings.position.ticker
    as the fallback ticker. It's the function used by the alerts router to filter
    trade alerts on the Alerts page by (source, ticker) pairs.
    """

    def test_returns_pairs_with_position_ticker_fallback(self):
        """When trade_alert_ticker is None, should fall back to position.ticker."""
        from services.data_availability import get_enabled_source_ticker_pairs

        profile = _make_profile(
            {
                "qualification": {
                    "alert_types": {
                        "reversals": {"enabled": True, "trade_alert_ticker": None},
                    },
                },
            }
        )
        pairs = get_enabled_source_ticker_pairs(profile)

        # position.ticker is MES1 (from _make_base_profile_dict)
        assert ("REV", "MES1") in pairs
        assert ("REVM", "MES1") in pairs

    def test_uses_explicit_trade_alert_ticker(self):
        """When trade_alert_ticker is set, should use it instead of position.ticker."""
        from services.data_availability import get_enabled_source_ticker_pairs

        profile = _make_profile(
            {
                "qualification": {
                    "alert_types": {
                        "reversals": {"enabled": True, "trade_alert_ticker": "SPX"},
                    },
                },
            }
        )
        pairs = get_enabled_source_ticker_pairs(profile)

        assert ("REV", "SPX") in pairs
        assert ("REVM", "SPX") in pairs
        # MES1 (position ticker) should NOT be in pairs for reversals
        assert ("REV", "MES1") not in pairs
        assert ("REVM", "MES1") not in pairs

    def test_mixed_tickers_for_different_types(self):
        """Different alert types can watch different tickers."""
        from services.data_availability import get_enabled_source_ticker_pairs

        profile = _make_profile(
            {
                "qualification": {
                    "alert_types": {
                        "reversals": {"enabled": True, "trade_alert_ticker": "SPX"},
                        "death_cross": {"enabled": True, "trade_alert_ticker": "MES1"},
                        "golden_cross": {"enabled": True, "trade_alert_ticker": "MES1"},
                    },
                },
            }
        )
        pairs = get_enabled_source_ticker_pairs(profile)

        assert ("REV", "SPX") in pairs
        assert ("REVM", "SPX") in pairs
        assert ("MAC", "MES1") in pairs
        # MAC for SPX should NOT be in pairs
        assert ("MAC", "SPX") not in pairs

    def test_disabled_types_excluded(self):
        """Disabled alert types should not appear in pairs."""
        from services.data_availability import get_enabled_source_ticker_pairs

        profile = _make_profile(
            {
                "qualification": {
                    "alert_types": {
                        "reversals": {"enabled": True, "trade_alert_ticker": "SPX"},
                        "death_cross": {"enabled": False},
                        "golden_cross": {"enabled": False},
                    },
                },
            }
        )
        pairs = get_enabled_source_ticker_pairs(profile)

        assert ("REV", "SPX") in pairs
        assert ("MAC", "MES1") not in pairs
        assert ("MAC", "SPX") not in pairs
