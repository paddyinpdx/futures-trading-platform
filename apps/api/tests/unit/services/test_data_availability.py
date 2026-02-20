"""
Unit tests for data availability service.
"""

from datetime import date
from typing import Any

import pytest

from schemas.backtest import ContextDataDay
from schemas.responses import DataHealthResponse
from schemas.trading_profiles import ProfileSettings
from services.data_availability import (
    AvailabilityResult,
    AvailabilityStatus,
    BacktestAvailabilityReport,
    ConditionsCheckResult,
    DayCheckResult,
    DataRequirement,
    DataType,
    LevelCheckResult,
    Priority,
    ZonesCheckResult,
    extract_requirements_from_profile,
)


# =============================================================================
# Fixtures
# =============================================================================


def _make_base_profile_dict() -> dict[str, Any]:
    """Create base profile settings as a dict for modification before validation."""
    return {
        "position": {
            "ticker": "MES",
            "quantity": 1,
        },
        "qualification": {},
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
        """Should always extract position ticker as a trade alerts requirement."""
        requirements = extract_requirements_from_profile(base_profile_settings)

        alert_reqs = [r for r in requirements if r.data_type == DataType.TRADE_ALERTS]
        assert len(alert_reqs) >= 1
        assert any(r.ticker == "MES" for r in alert_reqs)

    def test_position_ticker_has_trade_alerts_requirement(self, base_profile_settings):
        """Position ticker should have a TRADE_ALERTS requirement."""
        requirements = extract_requirements_from_profile(base_profile_settings)

        alert_reqs = [
            r for r in requirements if r.ticker == "MES" and r.data_type == DataType.TRADE_ALERTS
        ]
        assert len(alert_reqs) == 1
        assert alert_reqs[0].priority == Priority.TRADE_ALERTS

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
        assert ema_req.ticker == "MES"
        assert ema_req.priority == Priority.EXIT_CONDITIONS

    # NOTE: Tests for ExitCondition-based level/zone extraction removed.
    # stop_loss_points is now a simple positive float (points against trade).
    # Level-based and zone-based exit conditions no longer exist.

    def test_deduplicates_requirements(self, base_profile_settings):
        """Should not duplicate requirements for the same ticker/type/name."""
        requirements = extract_requirements_from_profile(base_profile_settings)

        # MES trade alerts should only appear once
        mes1_alert_reqs = [
            r for r in requirements if r.ticker == "MES" and r.data_type == DataType.TRADE_ALERTS
        ]
        assert len(mes1_alert_reqs) == 1

    def test_priority_order_in_extraction(self):
        """Requirements should be in priority order: trade_alerts first, then exit conditions."""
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

        # First should be trade alerts (MES) - highest priority
        assert requirements[0].ticker == "MES"
        assert requirements[0].data_type == DataType.TRADE_ALERTS
        assert requirements[0].priority == Priority.TRADE_ALERTS

        # Remaining should be exit conditions (EMA level, level sources, conditions, zones)
        remaining = requirements[1:]
        assert all(r.priority == Priority.EXIT_CONDITIONS for r in remaining)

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
                        ticker="MES",
                        priority=Priority.TRADE_ALERTS,
                    ),
                    status=AvailabilityStatus.OK,
                    available=1,
                    expected=1,
                ),
                AvailabilityResult(
                    requirement=DataRequirement(
                        data_type=DataType.PRICES,
                        ticker="MES",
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
                        ticker="MES",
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
                        ticker="MES",
                        priority=Priority.TRADE_ALERTS,
                    ),
                    status=AvailabilityStatus.OK,
                    available=1,
                    expected=1,
                ),
                AvailabilityResult(
                    requirement=DataRequirement(
                        data_type=DataType.PRICES,
                        ticker="MES",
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
                        ticker="MES",
                        priority=Priority.POSITION,
                    ),
                    status=AvailabilityStatus.OK,
                ),
                AvailabilityResult(
                    requirement=DataRequirement(
                        data_type=DataType.LEVELS,
                        ticker="MES",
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
                        ticker="MES",
                        priority=Priority.TRADE_ALERTS,
                    ),
                    status=AvailabilityStatus.OK,
                    available=3,
                    expected=2,
                ),
                AvailabilityResult(
                    requirement=DataRequirement(
                        data_type=DataType.PRICES,
                        ticker="MES",
                        priority=Priority.POSITION,
                    ),
                    status=AvailabilityStatus.PARTIAL,
                    coverage_pct=75.0,
                    missing=1000,
                ),
                AvailabilityResult(
                    requirement=DataRequirement(
                        data_type=DataType.LEVELS,
                        ticker="MES",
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
                        ticker="MES",
                        priority=Priority.TRADE_ALERTS,
                    ),
                    status=AvailabilityStatus.OK,
                    available=3,
                    expected=1,
                ),
                AvailabilityResult(
                    requirement=DataRequirement(
                        data_type=DataType.PRICES,
                        ticker="MES",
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
                        ticker="MES",
                        priority=Priority.TRADE_ALERTS,
                    ),
                    status=AvailabilityStatus.OK,
                    available=3,
                    expected=1,
                ),
                AvailabilityResult(
                    requirement=DataRequirement(
                        data_type=DataType.PRICES,
                        ticker="MES",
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

        pairs = _build_usable_alert_pairs(base_profile_settings, "MES")

        # Default: only reversals (REV + REVM) enabled; others disabled by default
        assert ("REV", "MES") in pairs
        assert ("REVM", "MES") in pairs  # REVM is also enabled when reversals enabled
        # mac, orb, etc. are disabled by default
        assert ("MAC", "MES") not in pairs
        assert ("ORB", "MES") not in pairs

    def test_boolean_format_backward_compatibility(self):
        """Old boolean format should work correctly (Pydantic coerces to objects)."""
        from services.data_availability import _build_usable_alert_pairs

        # Create profile with explicit reversals enabled, others disabled
        profile = _make_profile(
            {
                "qualification": {
                    "alert_types": {
                        "rev": {"enabled": True},
                        "mac": {"enabled": False},
                        "orb": {"enabled": False},
                    },
                },
            }
        )
        pairs = _build_usable_alert_pairs(profile, "SPX")

        assert ("REV", "SPX") in pairs
        assert ("REVM", "SPX") in pairs  # REVM is also enabled when reversals enabled
        assert ("MAC", "SPX") not in pairs  # mac disabled
        assert ("ORB", "SPX") not in pairs

    def test_all_types_use_position_ticker(self):
        """All enabled alert types should use the position ticker."""
        from services.data_availability import _build_usable_alert_pairs

        profile = _make_profile(
            {
                "qualification": {
                    "alert_types": {
                        "rev": {"enabled": True},
                        "mac": {"enabled": True},
                    },
                },
            }
        )
        pairs = _build_usable_alert_pairs(profile, "MES")

        # Both types use position ticker MES
        assert ("REV", "MES") in pairs
        assert ("REVM", "MES") in pairs
        assert ("MAC", "MES") in pairs
        # No SPX pairs since position ticker is MES
        assert ("REV", "SPX") not in pairs
        assert ("MAC", "SPX") not in pairs

    def test_stale_trade_alert_ticker_ignored(self):
        """Stale trade_alert_ticker in JSONB should be ignored — position ticker used."""
        from services.data_availability import _build_usable_alert_pairs

        profile = _make_profile(
            {
                "qualification": {
                    "alert_types": {
                        "rev": {"enabled": True, "trade_alert_ticker": "SPX"},
                    },
                },
            }
        )
        pairs = _build_usable_alert_pairs(profile, "MES")

        # Should use position ticker MES, NOT the stale trade_alert_ticker
        assert ("REV", "MES") in pairs
        assert ("REVM", "MES") in pairs
        assert ("REV", "SPX") not in pairs

    def test_disabled_alert_type_not_in_pairs(self):
        """Disabled alert types should not appear in usable pairs."""
        from services.data_availability import _build_usable_alert_pairs

        # Must have at least one alert type enabled per Pydantic validation
        profile = _make_profile(
            {
                "qualification": {
                    "alert_types": {
                        "rev": {"enabled": False},
                        "mac": {"enabled": True},
                    },
                },
            }
        )
        pairs = _build_usable_alert_pairs(profile, "MES")

        # Reversals should not be in pairs since disabled
        assert ("REV", "MES") not in pairs
        assert ("REVM", "MES") not in pairs
        # mac should be in pairs with position ticker
        assert ("MAC", "MES") in pairs

    def test_all_enabled_types_use_same_ticker(self):
        """All enabled types use the position ticker — no per-type ticker config."""
        from services.data_availability import _build_usable_alert_pairs

        profile = _make_profile(
            {
                "qualification": {
                    "alert_types": {
                        "rev": {"enabled": True},
                        "mac": {"enabled": True},
                        "orb": {"enabled": True},
                        "fvgrev": {"enabled": True},
                    },
                },
            }
        )
        pairs = _build_usable_alert_pairs(profile, "MES")

        assert ("REV", "MES") in pairs
        assert ("REVM", "MES") in pairs
        assert ("MAC", "MES") in pairs
        assert ("ORB", "MES") in pairs
        assert ("FVGREV", "MES") in pairs
        # REV, REVM, MAC, ORB, FVGREV — all MES
        assert len(pairs) == 5


class TestGetEnabledSourceTickerPairs:
    """Tests for get_enabled_source_ticker_pairs() public function.

    This function wraps _build_usable_alert_pairs(), using profile_settings.position.ticker
    as the ticker. It's the function used by the alerts router to filter
    trade alerts on the Alerts page by (source, ticker) pairs.
    """

    def test_returns_pairs_with_position_ticker(self):
        """All pairs should use position.ticker."""
        from services.data_availability import get_enabled_source_ticker_pairs

        profile = _make_profile(
            {
                "qualification": {
                    "alert_types": {
                        "rev": {"enabled": True},
                    },
                },
            }
        )
        pairs = get_enabled_source_ticker_pairs(profile)

        # position.ticker is MES (from _make_base_profile_dict)
        assert ("REV", "MES") in pairs
        assert ("REVM", "MES") in pairs

    def test_all_enabled_types_use_position_ticker(self):
        """All enabled alert types should use the position ticker."""
        from services.data_availability import get_enabled_source_ticker_pairs

        profile = _make_profile(
            {
                "qualification": {
                    "alert_types": {
                        "rev": {"enabled": True},
                        "mac": {"enabled": True},
                    },
                },
            }
        )
        pairs = get_enabled_source_ticker_pairs(profile)

        assert ("REV", "MES") in pairs
        assert ("REVM", "MES") in pairs
        assert ("MAC", "MES") in pairs

    def test_disabled_types_excluded(self):
        """Disabled alert types should not appear in pairs."""
        from services.data_availability import get_enabled_source_ticker_pairs

        profile = _make_profile(
            {
                "qualification": {
                    "alert_types": {
                        "rev": {"enabled": True},
                        "mac": {"enabled": False},
                    },
                },
            }
        )
        pairs = get_enabled_source_ticker_pairs(profile)

        assert ("REV", "MES") in pairs
        assert ("MAC", "MES") not in pairs


# =============================================================================
# DayCheckResult.serialize() Tests
# =============================================================================


def _make_day_check(
    *,
    levels: dict[str, LevelCheckResult] | None = None,
    conditions: ConditionsCheckResult | None = None,
    zones: ZonesCheckResult | None = None,
    check_date: date | None = None,
) -> DayCheckResult:
    """Factory for building DayCheckResult with controlled inputs."""
    if levels is None:
        # All-ok defaults matching LEVEL_SOURCES
        levels = {
            "KDL": LevelCheckResult(
                source="KDL",
                status="ok",
                present=[
                    "prior_rth_high",
                    "prior_rth_low",
                    "settlement",
                    "on_high",
                    "on_low",
                    "prior_halfback",
                ],
                missing=[],
                expected=[
                    "prior_rth_high",
                    "prior_rth_low",
                    "settlement",
                    "on_high",
                    "on_low",
                    "prior_halfback",
                ],
            ),
            "MPL": LevelCheckResult(
                source="MPL",
                status="ok",
                present=["val", "vah", "poc"],
                missing=[],
                expected=["val", "vah", "poc"],
            ),
            "MA": LevelCheckResult(
                source="MA",
                status="ok",
                present=["5m8EMA", "5m21EMA", "D8EMA", "D21EMA", "D50EMA", "D200EMA"],
                missing=[],
                expected=["5m8EMA", "5m21EMA", "D8EMA", "D21EMA", "D50EMA", "D200EMA"],
            ),
            "RVW": LevelCheckResult(
                source="RVW",
                status="ok",
                present=["rvw_d", "rvw_dalt", "rvw_w", "rvw_m", "rvw_q", "rvw_y"],
                missing=[],
                expected=["rvw_d", "rvw_dalt", "rvw_w", "rvw_m", "rvw_q", "rvw_y"],
            ),
            "2DVW": LevelCheckResult(
                source="2DVW",
                status="ok",
                present=["2dvw"],
                missing=[],
                expected=["2dvw"],
            ),
        }
    if conditions is None:
        conditions = ConditionsCheckResult(status="ok", has_data=True)
    if zones is None:
        zones = ZonesCheckResult(status="ok", nearby_count=3, total_count=5, threshold=50)

    return DayCheckResult(
        date=check_date or date(2026, 2, 18),
        ticker="MES",
        levels=levels,
        conditions=conditions,
        zones=zones,
    )


class TestDayCheckResultSerialize:
    """Tests for DayCheckResult.serialize()."""

    def test_serialize_all_ok(self):
        """All sources ok -> correct shape, overall_status == 'ok', date as ISO string."""
        result = _make_day_check()
        serialized = result.serialize()

        assert serialized["date"] == "2026-02-18"
        assert serialized["overall_status"] == "ok"
        assert isinstance(serialized["levels"], dict)
        assert isinstance(serialized["conditions"], dict)
        assert isinstance(serialized["zones"], dict)

        # Each level source should have status, count, expected
        for source in ["KDL", "MPL", "MA", "RVW", "2DVW"]:
            entry = serialized["levels"][source]
            assert entry["status"] == "ok"
            assert isinstance(entry["count"], int)
            assert isinstance(entry["expected"], list)

    def test_serialize_with_missing_levels(self):
        """Missing levels -> 'missing' key present in level entry, count < expected."""
        levels = {
            "KDL": LevelCheckResult(
                source="KDL",
                status="warning",
                present=["prior_rth_high", "prior_rth_low", "settlement", "on_high"],
                missing=["on_low", "prior_halfback"],
                expected=[
                    "prior_rth_high",
                    "prior_rth_low",
                    "settlement",
                    "on_high",
                    "on_low",
                    "prior_halfback",
                ],
            ),
            "MPL": LevelCheckResult(
                source="MPL",
                status="ok",
                present=["val", "vah", "poc"],
                missing=[],
                expected=["val", "vah", "poc"],
            ),
            "MA": LevelCheckResult(
                source="MA",
                status="ok",
                present=["5m8EMA", "5m21EMA", "D8EMA", "D21EMA", "D50EMA", "D200EMA"],
                missing=[],
                expected=["5m8EMA", "5m21EMA", "D8EMA", "D21EMA", "D50EMA", "D200EMA"],
            ),
            "RVW": LevelCheckResult(
                source="RVW",
                status="ok",
                present=["rvw_d", "rvw_dalt", "rvw_w", "rvw_m", "rvw_q", "rvw_y"],
                missing=[],
                expected=["rvw_d", "rvw_dalt", "rvw_w", "rvw_m", "rvw_q", "rvw_y"],
            ),
            "2DVW": LevelCheckResult(
                source="2DVW",
                status="ok",
                present=["2dvw"],
                missing=[],
                expected=["2dvw"],
            ),
        }
        result = _make_day_check(levels=levels)
        serialized = result.serialize()

        kdl = serialized["levels"]["KDL"]
        assert kdl["count"] == 4
        assert "missing" in kdl
        assert kdl["missing"] == ["on_low", "prior_halfback"]
        assert "missing" not in serialized["levels"]["MPL"]

    def test_serialize_with_stale_data(self):
        """Stale levels -> 'stale_minutes' key present."""
        levels = {
            "KDL": LevelCheckResult(
                source="KDL",
                status="ok",
                present=[
                    "prior_rth_high",
                    "prior_rth_low",
                    "settlement",
                    "on_high",
                    "on_low",
                    "prior_halfback",
                ],
                missing=[],
                expected=[
                    "prior_rth_high",
                    "prior_rth_low",
                    "settlement",
                    "on_high",
                    "on_low",
                    "prior_halfback",
                ],
            ),
            "MPL": LevelCheckResult(
                source="MPL",
                status="ok",
                present=["val", "vah", "poc"],
                missing=[],
                expected=["val", "vah", "poc"],
            ),
            "MA": LevelCheckResult(
                source="MA",
                status="warning",
                present=["5m8EMA", "5m21EMA", "D8EMA", "D21EMA", "D50EMA", "D200EMA"],
                missing=[],
                expected=["5m8EMA", "5m21EMA", "D8EMA", "D21EMA", "D50EMA", "D200EMA"],
                stale=["5m8EMA"],
                stale_minutes=12,
            ),
            "RVW": LevelCheckResult(
                source="RVW",
                status="ok",
                present=["rvw_d", "rvw_dalt", "rvw_w", "rvw_m", "rvw_q", "rvw_y"],
                missing=[],
                expected=["rvw_d", "rvw_dalt", "rvw_w", "rvw_m", "rvw_q", "rvw_y"],
            ),
            "2DVW": LevelCheckResult(
                source="2DVW",
                status="ok",
                present=["2dvw"],
                missing=[],
                expected=["2dvw"],
            ),
        }
        result = _make_day_check(levels=levels)
        serialized = result.serialize()

        ma = serialized["levels"]["MA"]
        assert ma["stale_minutes"] == 12
        assert "stale_minutes" not in serialized["levels"]["KDL"]

    def test_serialize_conditions_with_data(self):
        """Conditions present -> count == 1."""
        result = _make_day_check(conditions=ConditionsCheckResult(status="ok", has_data=True))
        serialized = result.serialize()

        assert serialized["conditions"]["count"] == 1
        assert serialized["conditions"]["status"] == "ok"

    def test_serialize_conditions_without_data(self):
        """Conditions missing -> count == 0."""
        result = _make_day_check(conditions=ConditionsCheckResult(status="error", has_data=False))
        serialized = result.serialize()

        assert serialized["conditions"]["count"] == 0
        assert serialized["conditions"]["status"] == "error"

    def test_serialize_zones(self):
        """Zones -> count = nearby, total = total."""
        result = _make_day_check(
            zones=ZonesCheckResult(status="ok", nearby_count=4, total_count=10, threshold=50)
        )
        serialized = result.serialize()

        assert serialized["zones"]["count"] == 4
        assert serialized["zones"]["total"] == 10

    def test_serialize_validates_as_context_data_day(self):
        """Output round-trips through ContextDataDay.model_validate()."""
        result = _make_day_check()
        serialized = result.serialize()

        ctx_day = ContextDataDay.model_validate(serialized)

        assert ctx_day.date == "2026-02-18"
        assert ctx_day.overall_status == "ok"
        assert "KDL" in ctx_day.levels
        assert isinstance(ctx_day.levels["KDL"], DataHealthResponse)
        assert isinstance(ctx_day.conditions, DataHealthResponse)
        assert isinstance(ctx_day.zones, DataHealthResponse)

    def test_serialize_validates_with_degraded_status(self):
        """Secondary source error -> overall_status == 'degraded', still validates."""
        levels = {
            "KDL": LevelCheckResult(
                source="KDL",
                status="ok",
                present=[
                    "prior_rth_high",
                    "prior_rth_low",
                    "settlement",
                    "on_high",
                    "on_low",
                    "prior_halfback",
                ],
                missing=[],
                expected=[
                    "prior_rth_high",
                    "prior_rth_low",
                    "settlement",
                    "on_high",
                    "on_low",
                    "prior_halfback",
                ],
            ),
            "MPL": LevelCheckResult(
                source="MPL",
                status="ok",
                present=["val", "vah", "poc"],
                missing=[],
                expected=["val", "vah", "poc"],
            ),
            "MA": LevelCheckResult(
                source="MA",
                status="error",
                present=[],
                missing=["5m8EMA", "5m21EMA", "D8EMA", "D21EMA", "D50EMA", "D200EMA"],
                expected=["5m8EMA", "5m21EMA", "D8EMA", "D21EMA", "D50EMA", "D200EMA"],
            ),
            "RVW": LevelCheckResult(
                source="RVW",
                status="ok",
                present=["rvw_d", "rvw_dalt", "rvw_w", "rvw_m", "rvw_q", "rvw_y"],
                missing=[],
                expected=["rvw_d", "rvw_dalt", "rvw_w", "rvw_m", "rvw_q", "rvw_y"],
            ),
            "2DVW": LevelCheckResult(
                source="2DVW",
                status="ok",
                present=["2dvw"],
                missing=[],
                expected=["2dvw"],
            ),
        }
        result = _make_day_check(levels=levels)
        serialized = result.serialize()

        assert serialized["overall_status"] == "degraded"

        # Should still validate
        ctx_day = ContextDataDay.model_validate(serialized)
        assert ctx_day.overall_status == "degraded"
        assert ctx_day.levels["MA"].count == 0
        assert ctx_day.levels["MA"].missing == [
            "5m8EMA",
            "5m21EMA",
            "D8EMA",
            "D21EMA",
            "D50EMA",
            "D200EMA",
        ]


# =============================================================================
# DayCheckResult.format_log() Tests
# =============================================================================


class TestDayCheckResultFormatLog:
    """Tests for DayCheckResult.format_log()."""

    def test_format_log_all_ok(self):
        """All ok -> 'Context: KDL ok (6/6) | ...', no 'missing:'."""
        result = _make_day_check()
        log = result.format_log()

        assert log.startswith("Context: ")
        assert "KDL ok (6/6)" in log
        assert "MPL ok (3/3)" in log
        assert "MA ok (6/6)" in log
        assert "missing:" not in log

    def test_format_log_with_missing(self):
        """Missing levels -> includes 'missing: ...' names."""
        levels = {
            "KDL": LevelCheckResult(
                source="KDL",
                status="warning",
                present=["prior_rth_high", "prior_rth_low", "settlement", "on_high"],
                missing=["on_low", "prior_halfback"],
                expected=[
                    "prior_rth_high",
                    "prior_rth_low",
                    "settlement",
                    "on_high",
                    "on_low",
                    "prior_halfback",
                ],
            ),
            "MPL": LevelCheckResult(
                source="MPL",
                status="ok",
                present=["val", "vah", "poc"],
                missing=[],
                expected=["val", "vah", "poc"],
            ),
            "MA": LevelCheckResult(
                source="MA",
                status="ok",
                present=["5m8EMA", "5m21EMA", "D8EMA", "D21EMA", "D50EMA", "D200EMA"],
                missing=[],
                expected=["5m8EMA", "5m21EMA", "D8EMA", "D21EMA", "D50EMA", "D200EMA"],
            ),
            "RVW": LevelCheckResult(
                source="RVW",
                status="ok",
                present=["rvw_d", "rvw_dalt", "rvw_w", "rvw_m", "rvw_q", "rvw_y"],
                missing=[],
                expected=["rvw_d", "rvw_dalt", "rvw_w", "rvw_m", "rvw_q", "rvw_y"],
            ),
            "2DVW": LevelCheckResult(
                source="2DVW",
                status="ok",
                present=["2dvw"],
                missing=[],
                expected=["2dvw"],
            ),
        }
        result = _make_day_check(levels=levels)
        log = result.format_log()

        assert "KDL warning (4/6, missing: on_low, prior_halfback)" in log

    def test_format_log_truncates_many_missing(self):
        """4+ missing -> shows first 3 + '...'."""
        levels = {
            "KDL": LevelCheckResult(
                source="KDL",
                status="error",
                present=["prior_rth_high"],
                missing=["prior_rth_low", "settlement", "on_high", "on_low", "prior_halfback"],
                expected=[
                    "prior_rth_high",
                    "prior_rth_low",
                    "settlement",
                    "on_high",
                    "on_low",
                    "prior_halfback",
                ],
            ),
            "MPL": LevelCheckResult(
                source="MPL",
                status="ok",
                present=["val", "vah", "poc"],
                missing=[],
                expected=["val", "vah", "poc"],
            ),
            "MA": LevelCheckResult(
                source="MA",
                status="ok",
                present=["5m8EMA", "5m21EMA", "D8EMA", "D21EMA", "D50EMA", "D200EMA"],
                missing=[],
                expected=["5m8EMA", "5m21EMA", "D8EMA", "D21EMA", "D50EMA", "D200EMA"],
            ),
            "RVW": LevelCheckResult(
                source="RVW",
                status="ok",
                present=["rvw_d", "rvw_dalt", "rvw_w", "rvw_m", "rvw_q", "rvw_y"],
                missing=[],
                expected=["rvw_d", "rvw_dalt", "rvw_w", "rvw_m", "rvw_q", "rvw_y"],
            ),
            "2DVW": LevelCheckResult(
                source="2DVW",
                status="ok",
                present=["2dvw"],
                missing=[],
                expected=["2dvw"],
            ),
        }
        result = _make_day_check(levels=levels)
        log = result.format_log()

        # First 3 missing shown, then "..."
        assert "prior_rth_low, settlement, on_high..." in log
        # 4th and 5th missing NOT shown individually
        assert "on_low" not in log
        assert "prior_halfback" not in log

    def test_format_log_conditions_and_zones(self):
        """Always ends with conditions and zones segments."""
        # Conditions present
        result = _make_day_check(
            conditions=ConditionsCheckResult(status="ok", has_data=True),
            zones=ZonesCheckResult(status="ok", nearby_count=3, total_count=5, threshold=50),
        )
        log = result.format_log()

        assert "Conditions ok" in log
        assert "Zones: 3/5" in log

        # Conditions missing
        result2 = _make_day_check(
            conditions=ConditionsCheckResult(status="error", has_data=False),
            zones=ZonesCheckResult(status="ok", nearby_count=0, total_count=0, threshold=50),
        )
        log2 = result2.format_log()

        assert "Conditions missing" in log2
        assert "Zones: 0/0" in log2


# =============================================================================
# ContextDataDay Pydantic Model Tests
# =============================================================================


class TestContextDataDayModel:
    """Tests for ContextDataDay Pydantic model validation."""

    def test_validates_minimal_context_data(self):
        """Minimal valid dict validates correctly."""
        data = {
            "date": "2026-02-18",
            "overall_status": "ok",
            "levels": {
                "KDL": {"status": "ok", "count": 6},
            },
            "conditions": {"status": "ok", "count": 1},
            "zones": {"status": "ok", "count": 3, "total": 5},
        }
        ctx = ContextDataDay.model_validate(data)

        assert ctx.date == "2026-02-18"
        assert ctx.overall_status == "ok"
        assert ctx.conditions.status == "ok"
        assert ctx.zones.count == 3

    def test_levels_parsed_as_data_health_response(self):
        """Level entries parsed as DataHealthResponse instances with correct fields."""
        data = {
            "date": "2026-02-18",
            "overall_status": "warning",
            "levels": {
                "KDL": {
                    "status": "warning",
                    "count": 4,
                    "expected": [
                        "prior_rth_high",
                        "prior_rth_low",
                        "settlement",
                        "on_high",
                        "on_low",
                        "prior_halfback",
                    ],
                    "missing": ["on_low", "prior_halfback"],
                },
            },
            "conditions": {"status": "ok", "count": 1},
            "zones": {"status": "ok", "count": 0, "total": 0},
        }
        ctx = ContextDataDay.model_validate(data)

        kdl = ctx.levels["KDL"]
        assert isinstance(kdl, DataHealthResponse)
        assert kdl.status == "warning"
        assert kdl.count == 4
        assert kdl.missing == ["on_low", "prior_halfback"]
        assert kdl.expected is not None
        assert len(kdl.expected) == 6

    def test_conditions_parsed_as_data_health_response(self):
        """Conditions field is a DataHealthResponse."""
        data = {
            "date": "2026-02-18",
            "overall_status": "degraded",
            "levels": {},
            "conditions": {"status": "error", "count": 0},
            "zones": {"status": "ok", "count": 0, "total": 0},
        }
        ctx = ContextDataDay.model_validate(data)

        assert isinstance(ctx.conditions, DataHealthResponse)
        assert ctx.conditions.status == "error"
        assert ctx.conditions.count == 0

    def test_extra_fields_ignored(self):
        """Extra fields in level entries don't cause validation errors."""
        data = {
            "date": "2026-02-18",
            "overall_status": "ok",
            "levels": {
                "KDL": {"status": "ok", "count": 6, "some_extra_field": True},
            },
            "conditions": {"status": "ok", "count": 1},
            "zones": {"status": "ok", "count": 3, "total": 5},
        }
        # Should not raise
        ctx = ContextDataDay.model_validate(data)
        assert ctx.levels["KDL"].status == "ok"
