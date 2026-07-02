"""
Unit tests for data availability service.
"""

from datetime import date, datetime
from typing import Any

import pytest

from constants.levels import LEVEL_SOURCES, SOURCE_CADENCE
from constants.market import PT_TZ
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
from utils.instruments import is_market_open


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
            "max_open_contracts_rth": 3,
            "exit_settings": {
                "stop_loss": {"initial": 10.0},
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

    def test_only_position_ticker_extracted_for_prices(self):
        """Only position ticker should produce price requirements."""
        profile = _make_profile()
        requirements = extract_requirements_from_profile(profile)

        # SPX should NOT be added as a price requirement (we only check position ticker)
        spx_price_req = next(
            (r for r in requirements if r.ticker == "SPX" and r.data_type == DataType.PRICES), None
        )
        assert spx_price_req is None

    # NOTE: Tests for ExitCondition-based level/zone extraction removed.
    # stop_loss.initial is now a simple positive float (points against trade).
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
        profile = _make_profile(
            {
                "management": {
                    "exit_settings": {
                        "stop_loss": {"initial": 10.0},
                    },
                },
            }
        )

        requirements = extract_requirements_from_profile(profile)

        # First should be trade alerts (MES) - highest priority
        assert requirements[0].ticker == "MES"
        assert requirements[0].data_type == DataType.TRADE_ALERTS
        assert requirements[0].priority == Priority.TRADE_ALERTS

        # Remaining should be exit conditions (level sources, conditions, zones)
        remaining = requirements[1:]
        assert all(r.priority == Priority.EXIT_CONDITIONS for r in remaining)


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
        """Should show the failure message when trade alerts are missing."""
        report = BacktestAvailabilityReport(
            profile_name="test",
            date_range=(date(2025, 1, 15), date(2025, 1, 15)),
            results=[
                AvailabilityResult(
                    requirement=DataRequirement(
                        data_type=DataType.TRADE_ALERTS,
                        ticker="BADTICKER",
                        priority=Priority.TRADE_ALERTS,
                    ),
                    status=AvailabilityStatus.MISSING,
                    available=0,
                    expected=1,
                )
            ],
        )

        summary = report.summary

        assert "No trade alerts found" in summary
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
        """Default config should enable FVGREV."""
        from services.data_availability import _build_usable_alert_pairs

        pairs = _build_usable_alert_pairs(base_profile_settings, "MES")

        assert ("FVGREV", "MES") in pairs

    def test_boolean_format_backward_compatibility(self):
        """Old boolean format should work correctly (Pydantic coerces to objects)."""
        from services.data_availability import _build_usable_alert_pairs

        profile = _make_profile(
            {
                "qualification": {
                    "alert_types": {
                        "fvgrev": {"enabled": True},
                    },
                },
            }
        )
        pairs = _build_usable_alert_pairs(profile, "SPX")

        assert ("FVGREV", "SPX") in pairs

    def test_all_types_use_position_ticker(self):
        """All enabled alert types should use the position ticker.

        Post-HTFMR work, BBREV is no longer a trade-opening pathway —
        only FVGREV remains in the alert_types pathway set. Legacy
        `bbrev` blocks in stored JSONB are silently stripped on load.
        """
        from services.data_availability import _build_usable_alert_pairs

        profile = _make_profile(
            {
                "qualification": {
                    "alert_types": {
                        "fvgrev": {"enabled": True},
                    },
                },
            }
        )
        pairs = _build_usable_alert_pairs(profile, "MES")

        assert ("FVGREV", "MES") in pairs
        # BBREV_CROSS is no longer a pathway → must not appear regardless
        # of any legacy bbrev block. Defensive: if a later refactor
        # re-introduces BBREV as a pathway, this assertion will catch it.
        assert ("BBREV_CROSS", "MES") not in pairs
        assert ("FVGREV", "SPX") not in pairs

    def test_stale_trade_alert_ticker_ignored(self):
        """Stale trade_alert_ticker in JSONB should be ignored — position ticker used."""
        from services.data_availability import _build_usable_alert_pairs

        profile = _make_profile(
            {
                "qualification": {
                    "alert_types": {
                        "fvgrev": {"enabled": True, "trade_alert_ticker": "SPX"},
                    },
                },
            }
        )
        pairs = _build_usable_alert_pairs(profile, "MES")

        assert ("FVGREV", "MES") in pairs
        assert ("FVGREV", "SPX") not in pairs

    def test_disabled_alert_type_not_in_pairs(self):
        """Disabled alert types should not appear in usable pairs.

        Disabling fvgrev requires another source enabled to satisfy
        `at_least_one_pathway_enabled` — we enable lrctag for that.
        """
        from services.data_availability import _build_usable_alert_pairs

        profile = _make_profile(
            {
                "qualification": {
                    "alert_types": {
                        "fvgrev": {"enabled": False},
                        "lrctag": {"enabled": True},  # satisfies the pathway validator
                    },
                },
            }
        )
        pairs = _build_usable_alert_pairs(profile, "MES")

        assert ("FVGREV", "MES") not in pairs
        # LRCTAG is enabled, so its pair IS present.
        assert ("LRCTAG", "MES") in pairs
        assert ("BBREV_CROSS", "MES") not in pairs

    def test_all_enabled_types_use_same_ticker(self):
        """All enabled types use the position ticker — no per-type ticker config.

        Only FVGREV remains in alert_types after BBREV's pathway removal,
        so this test now verifies the single-pathway case is correctly
        ticker-bound.
        """
        from services.data_availability import _build_usable_alert_pairs

        profile = _make_profile(
            {
                "qualification": {
                    "alert_types": {
                        "fvgrev": {"enabled": True},
                    },
                },
            }
        )
        pairs = _build_usable_alert_pairs(profile, "MES")

        assert ("FVGREV", "MES") in pairs
        # Position ticker is exclusively used; no SPX/etc. leakage.
        assert all(t == "MES" for _, t in pairs)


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
                        "fvgrev": {"enabled": True},
                    },
                },
            }
        )
        pairs = get_enabled_source_ticker_pairs(profile)

        assert ("FVGREV", "MES") in pairs

    def test_all_enabled_types_use_position_ticker(self):
        """All enabled alert types should use the position ticker.

        BBREV-as-pathway removal: only FVGREV remains as a pathway in
        alert_types, so the assertion set shrinks accordingly.
        """
        from services.data_availability import get_enabled_source_ticker_pairs

        profile = _make_profile(
            {
                "qualification": {
                    "alert_types": {
                        "fvgrev": {"enabled": True},
                    },
                },
            }
        )
        pairs = get_enabled_source_ticker_pairs(profile)

        assert ("FVGREV", "MES") in pairs
        # BBREV_CROSS is no longer a pathway and must not appear.
        assert ("BBREV_CROSS", "MES") not in pairs

    def test_disabled_types_excluded(self):
        """Disabled alert types should not appear in pairs."""
        from services.data_availability import get_enabled_source_ticker_pairs

        profile = _make_profile(
            {
                "qualification": {
                    "alert_types": {
                        "fvgrev": {"enabled": True},
                        "bbrev": {"enabled": False},
                    },
                },
            }
        )
        pairs = get_enabled_source_ticker_pairs(profile)

        assert ("FVGREV", "MES") in pairs
        assert ("BBREV_CROSS", "MES") not in pairs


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
        # All-ok defaults matching LEVEL_SOURCES (all DB-sourced from TradingView)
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
            "VPL": LevelCheckResult(
                source="VPL",
                status="ok",
                present=["c_poc", "c_vah", "c_val"],
                missing=[],
                expected=["c_poc", "c_vah", "c_val"],
            ),
            "RVW": LevelCheckResult(
                source="RVW",
                status="ok",
                present=["rvw_d", "rvw_w", "rvw_m", "rvw_q", "rvw_y"],
                missing=[],
                expected=["rvw_d", "rvw_w", "rvw_m", "rvw_q", "rvw_y"],
            ),
            "MA": LevelCheckResult(
                source="MA",
                status="ok",
                present=["D5SMA", "D8EMA", "D21EMA", "D50SMA", "D200SMA"],
                missing=[],
                expected=["D5SMA", "D8EMA", "D21EMA", "D50SMA", "D200SMA"],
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

        # All level sources should be present (all DB-sourced from TradingView)
        for source in ["KDL", "VPL", "RVW", "MA", "2DVW"]:
            entry = serialized["levels"][source]
            assert entry["status"] == "ok"
            assert isinstance(entry["count"], int)
            assert isinstance(entry["expected"], list)

        # RVW includes D/W/M/Q/Y (all from TradingView)
        rvw_entry = serialized["levels"]["RVW"]
        assert set(rvw_entry["expected"]) == {
            "rvw_d",
            "rvw_w",
            "rvw_m",
            "rvw_q",
            "rvw_y",
        }

        # MA is DB-sourced, not auto-calculated
        ma_entry = serialized["levels"]["MA"]
        assert "auto_calculated" not in ma_entry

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
            "VPL": LevelCheckResult(
                source="VPL",
                status="ok",
                present=["poc"],
                missing=[],
                expected=["poc"],
            ),
            "RVW": LevelCheckResult(
                source="RVW",
                status="ok",
                present=["rvw_m", "rvw_q", "rvw_y"],
                missing=[],
                expected=["rvw_m", "rvw_q", "rvw_y"],
            ),
        }
        result = _make_day_check(levels=levels)
        serialized = result.serialize()

        kdl = serialized["levels"]["KDL"]
        assert kdl["count"] == 4
        assert "missing" in kdl
        assert kdl["missing"] == ["on_low", "prior_halfback"]
        assert "missing" not in serialized["levels"]["VPL"]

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
            "VPL": LevelCheckResult(
                source="VPL",
                status="ok",
                present=["poc"],
                missing=[],
                expected=["poc"],
            ),
            "RVW": LevelCheckResult(
                source="RVW",
                status="warning",
                present=["rvw_m", "rvw_q", "rvw_y"],
                missing=[],
                expected=["rvw_m", "rvw_q", "rvw_y"],
                stale=["rvw_m"],
                stale_minutes=12,
            ),
        }
        result = _make_day_check(levels=levels)
        serialized = result.serialize()

        rvw = serialized["levels"]["RVW"]
        assert rvw["stale_minutes"] == 12
        assert "stale_minutes" not in serialized["levels"]["KDL"]

    def test_serialize_conditions_auto_calculated(self):
        """Conditions always show as auto-calculated (CF computed from price ticks)."""
        result = _make_day_check(conditions=ConditionsCheckResult(status="ok", has_data=True))
        serialized = result.serialize()

        assert serialized["conditions"]["status"] == "ok"
        assert serialized["conditions"]["count"] == 0
        assert serialized["conditions"]["auto_calculated"] == ["Bull CF", "Bear CF"]

    def test_serialize_conditions_auto_calculated_regardless_of_cond_status(self):
        """Even when COND indicator is missing, conditions shows ok (CF is auto-calculated)."""
        result = _make_day_check(conditions=ConditionsCheckResult(status="error", has_data=False))
        serialized = result.serialize()

        assert serialized["conditions"]["status"] == "ok"
        assert serialized["conditions"]["auto_calculated"] == ["Bull CF", "Bear CF"]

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
        """Secondary source error -> overall_status == 'degraded', still validates.

        RVW is a SECONDARY_SOURCE; error status triggers 'degraded' overall.
        Only DB-sourced levels (rvw_m, rvw_q, rvw_y) are in expected/missing.
        """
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
            "VPL": LevelCheckResult(
                source="VPL",
                status="ok",
                present=["poc"],
                missing=[],
                expected=["poc"],
            ),
            "RVW": LevelCheckResult(
                source="RVW",
                status="error",
                present=[],
                missing=["rvw_m", "rvw_q", "rvw_y"],
                expected=["rvw_m", "rvw_q", "rvw_y"],
            ),
        }
        result = _make_day_check(levels=levels)
        serialized = result.serialize()

        assert serialized["overall_status"] == "degraded"

        # Should still validate
        ctx_day = ContextDataDay.model_validate(serialized)
        assert ctx_day.overall_status == "degraded"
        assert ctx_day.levels["RVW"].count == 0
        assert ctx_day.levels["RVW"].missing == [
            "rvw_m",
            "rvw_q",
            "rvw_y",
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
        assert "VPL ok (3/3)" in log
        assert "RVW ok (5/5)" in log
        # MA and 2DVW are now DB-sourced from TradingView, not auto-calculated
        assert "MA auto-calculated" not in log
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
            "VPL": LevelCheckResult(
                source="VPL",
                status="ok",
                present=["poc"],
                missing=[],
                expected=["poc"],
            ),
            "RVW": LevelCheckResult(
                source="RVW",
                status="ok",
                present=["rvw_m", "rvw_q", "rvw_y"],
                missing=[],
                expected=["rvw_m", "rvw_q", "rvw_y"],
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
            "VPL": LevelCheckResult(
                source="VPL",
                status="ok",
                present=["poc"],
                missing=[],
                expected=["poc"],
            ),
            "RVW": LevelCheckResult(
                source="RVW",
                status="ok",
                present=["rvw_m", "rvw_q", "rvw_y"],
                missing=[],
                expected=["rvw_m", "rvw_q", "rvw_y"],
            ),
        }
        result = _make_day_check(levels=levels)
        log = result.format_log()

        # First 3 missing shown, then "..."
        assert "prior_rth_low, settlement, on_high..." in log
        # 4th and 5th missing NOT shown individually
        assert "on_low" not in log
        assert "prior_halfback" not in log

    def test_format_log_cf_and_zones(self):
        """Always ends with CF auto-calculated and zones segments."""
        result = _make_day_check(
            zones=ZonesCheckResult(status="ok", nearby_count=3, total_count=5, threshold=50),
        )
        log = result.format_log()

        assert "CF auto-calculated" in log
        assert "Zones: 3/5" in log

        # Different zone counts
        result2 = _make_day_check(
            zones=ZonesCheckResult(status="ok", nearby_count=0, total_count=0, threshold=50),
        )
        log2 = result2.format_log()

        assert "CF auto-calculated" in log2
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


class TestLevelStalenessGate:
    """The level-staleness gate delegates to is_market_open(extended) — spot-check the
    boundaries that matter for a futures feed (halt / weekend / overnight)."""

    @staticmethod
    def _pt(y, mo, d, h, mi):
        return datetime(y, mo, d, h, mi, tzinfo=PT_TZ)

    def _gate(self, dt):
        return is_market_open("MNQ", dt, allow_extended_hours=True)

    def test_weekday_overnight_expected(self):
        # Wednesday 2026-07-01 23:30 PT — overnight Globex, feed streaming.
        assert self._gate(self._pt(2026, 7, 1, 23, 30)) is True

    def test_daily_maintenance_halt_not_expected(self):
        # 14:30 PT falls in the 14:15–15:00 PT halt.
        assert self._gate(self._pt(2026, 7, 2, 14, 30)) is False

    def test_saturday_not_expected(self):
        assert self._gate(self._pt(2026, 7, 4, 10, 0)) is False

    def test_sunday_before_reopen_not_expected(self):
        assert self._gate(self._pt(2026, 7, 5, 12, 0)) is False


def test_every_level_source_has_a_cadence():
    # Every source shown in Levels Data must carry a cadence label + threshold.
    for source in LEVEL_SOURCES:
        assert source in SOURCE_CADENCE, f"{source} missing from SOURCE_CADENCE"
        assert SOURCE_CADENCE[source].label
        assert SOURCE_CADENCE[source].stale_after_min > 0
