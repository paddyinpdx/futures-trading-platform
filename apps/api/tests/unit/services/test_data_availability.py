"""
Unit tests for data availability service.
"""

from datetime import date


from services.data_availability import (
    AvailabilityResult,
    AvailabilityStatus,
    BacktestAvailabilityReport,
    DataRequirement,
    DataType,
    Priority,
    extract_requirements_from_profile,
)


class TestExtractRequirementsFromProfile:
    """Tests for extracting data requirements from a profile."""

    def test_extracts_position_ticker(self):
        """Should always extract position ticker as a price requirement."""
        profile = {
            "position": {"ticker": "MES1"},
            "management": {},
        }

        requirements = extract_requirements_from_profile(profile)

        price_reqs = [r for r in requirements if r.data_type == DataType.PRICES]
        assert len(price_reqs) >= 1
        assert any(r.ticker == "MES1" for r in price_reqs)

    def test_position_ticker_has_position_priority(self):
        """Position ticker PRICES requirement should have POSITION priority."""
        profile = {
            "position": {"ticker": "MES1"},
            "management": {},
        }

        requirements = extract_requirements_from_profile(profile)

        # Find the PRICES requirement for position ticker (not TRADE_ALERTS)
        position_price_req = next(
            r
            for r in requirements
            if r.ticker == "MES1"
            and r.source == "position.ticker"
            and r.data_type == DataType.PRICES
        )
        assert position_price_req.priority == Priority.POSITION

    def test_defaults_to_mes1_when_no_position(self):
        """Should default to MES1 if no position ticker specified."""
        profile = {"management": {}}

        requirements = extract_requirements_from_profile(profile)

        assert any(r.ticker == "MES1" for r in requirements)

    def test_extracts_restriction_tickers(self):
        """Should extract price restrictions with highest priority."""
        profile = {
            "position": {"ticker": "MES1"},
            "management": {
                "restrictions": [
                    {"type": "price", "ticker": "SPX", "operator": "above", "value": 6000},
                    {"type": "time", "operator": "after", "value": "09:30"},  # No ticker
                ]
            },
        }

        requirements = extract_requirements_from_profile(profile)

        spx_req = next((r for r in requirements if r.ticker == "SPX"), None)
        assert spx_req is not None
        assert spx_req.data_type == DataType.PRICES
        assert spx_req.priority == Priority.RESTRICTIONS

    def test_extracts_ema_exit_as_level(self):
        """Should extract legacy EMA exit as a level requirement."""
        profile = {
            "position": {"ticker": "MES1"},
            "management": {"exit_on_loss_of_ema": {"ema": 8, "reclaim_minutes": 10}},
        }

        requirements = extract_requirements_from_profile(profile)

        level_reqs = [r for r in requirements if r.data_type == DataType.LEVELS]
        assert len(level_reqs) == 1
        assert level_reqs[0].name == "5m8EMA"
        assert level_reqs[0].ticker == "MES1"
        assert level_reqs[0].priority == Priority.EXIT_CONDITIONS

    def test_extracts_exit_condition_with_level(self):
        """Should extract exit conditions that reference levels."""
        profile = {
            "position": {"ticker": "MES1"},
            "management": {
                "long_exit_settings": {
                    "take_profit": {
                        "watch_ticker": "SPX",
                        "level_name": "PrevHigh",
                    }
                }
            },
        }

        requirements = extract_requirements_from_profile(profile)

        level_reqs = [r for r in requirements if r.data_type == DataType.LEVELS]
        assert any(r.ticker == "SPX" and r.name == "PrevHigh" for r in level_reqs)

    def test_extracts_exit_condition_with_zone(self):
        """Should extract exit conditions that reference zones."""
        profile = {
            "position": {"ticker": "MES1"},
            "management": {
                "short_exit_settings": {
                    "stop_loss": {
                        "watch_ticker": "SPX",
                        "zone_type": "supply",
                        "zone_entry_points": 5,
                    }
                }
            },
        }

        requirements = extract_requirements_from_profile(profile)

        zone_reqs = [r for r in requirements if r.data_type == DataType.ZONES]
        assert len(zone_reqs) == 1
        assert zone_reqs[0].ticker == "SPX"

    def test_extracts_exit_condition_with_static_price(self):
        """Should extract exit conditions with static price as price requirement."""
        profile = {
            "position": {"ticker": "MES1"},
            "management": {
                "long_exit_settings": {
                    "stop_loss": {
                        "watch_ticker": "MNQ1",
                        "static_price": 6000.0,
                    }
                }
            },
        }

        requirements = extract_requirements_from_profile(profile)

        price_reqs = [r for r in requirements if r.data_type == DataType.PRICES]
        assert any(r.ticker == "MNQ1" for r in price_reqs)

    def test_deduplicates_requirements(self):
        """Should not duplicate requirements for the same ticker/type/name."""
        profile = {
            "position": {"ticker": "MES1"},
            "management": {
                "restrictions": [
                    {"type": "price", "ticker": "MES1", "operator": "above", "value": 6000},
                ],
            },
        }

        requirements = extract_requirements_from_profile(profile)

        # MES1 prices should only appear once even though it's both position and restriction
        mes1_price_reqs = [
            r for r in requirements if r.ticker == "MES1" and r.data_type == DataType.PRICES
        ]
        assert len(mes1_price_reqs) == 1

    def test_priority_order_in_extraction(self):
        """Requirements should be in priority order: trade_alerts, restrictions, position, exit."""
        profile = {
            "position": {"ticker": "MES1"},
            "management": {
                "restrictions": [
                    {"type": "price", "ticker": "SPX", "operator": "above", "value": 6000},
                ],
                "exit_on_loss_of_ema": {"ema": 8},
            },
        }

        requirements = extract_requirements_from_profile(profile)

        # First should be trade alerts (MES1) - highest priority
        assert requirements[0].ticker == "MES1"
        assert requirements[0].data_type == DataType.TRADE_ALERTS
        assert requirements[0].priority == Priority.TRADE_ALERTS

        # Second should be restriction (SPX)
        assert requirements[1].ticker == "SPX"
        assert requirements[1].priority == Priority.RESTRICTIONS

        # Position prices should come before exit conditions
        position_price_idx = next(
            i
            for i, r in enumerate(requirements)
            if r.source == "position.ticker" and r.data_type == DataType.PRICES
        )
        ema_idx = next(i for i, r in enumerate(requirements) if "ema" in r.source.lower())
        assert position_price_idx < ema_idx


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
                        ticker="SPX",
                        priority=Priority.RESTRICTIONS,
                    ),
                    status=AvailabilityStatus.OK,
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
        restrictions_idx = summary.find("Restrictions")
        position_idx = summary.find("Position")
        exit_idx = summary.find("Exit Conditions")

        assert trade_alerts_idx < restrictions_idx < position_idx < exit_idx

        # Check statuses are shown
        assert "[OK]" in summary
        assert "[PARTIAL]" in summary
        assert "[MISSING]" in summary

        # Check final status
        assert "CAN PROCEED (with gaps)" in summary


class TestPriority:
    """Tests for priority labels."""

    def test_label_restrictions(self):
        assert Priority.label(Priority.RESTRICTIONS) == "Restrictions"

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

    def test_default_config_returns_all_enabled_types(self):
        """Default config should enable REV and MAC for position ticker."""
        from services.data_availability import _build_usable_alert_pairs

        profile = {"qualification": {}}
        pairs = _build_usable_alert_pairs(profile, "MES1")

        # Default: reversals, death_cross, golden_cross enabled; orb disabled
        assert ("REV", "MES1") in pairs
        assert ("MAC", "MES1") in pairs
        assert ("ORB", "MES1") not in pairs

    def test_boolean_format_backward_compatibility(self):
        """Old boolean format should work correctly."""
        from services.data_availability import _build_usable_alert_pairs

        profile = {
            "qualification": {
                "alert_types": {
                    "reversals": True,
                    "death_cross": False,
                    "golden_cross": False,
                    "orb": False,
                }
            }
        }
        pairs = _build_usable_alert_pairs(profile, "SPX")

        assert ("REV", "SPX") in pairs
        assert ("MAC", "SPX") not in pairs  # Both death_cross and golden_cross disabled
        assert ("ORB", "SPX") not in pairs

    def test_new_object_format_with_custom_ticker(self):
        """New object format should use trade_alert_ticker."""
        from services.data_availability import _build_usable_alert_pairs

        profile = {
            "qualification": {
                "alert_types": {
                    "reversals": {"enabled": True, "trade_alert_ticker": "SPX"},
                    "death_cross": {"enabled": True, "trade_alert_ticker": "MES1"},
                    "golden_cross": {"enabled": True, "trade_alert_ticker": "MES1"},
                }
            }
        }
        pairs = _build_usable_alert_pairs(profile, "MES1")

        # Reversals configured for SPX
        assert ("REV", "SPX") in pairs
        assert ("REV", "MES1") not in pairs

        # MAC configured for MES1
        assert ("MAC", "MES1") in pairs
        assert ("MAC", "SPX") not in pairs

    def test_null_trade_alert_ticker_falls_back_to_position(self):
        """When trade_alert_ticker is null, should use position ticker."""
        from services.data_availability import _build_usable_alert_pairs

        profile = {
            "qualification": {
                "alert_types": {
                    "reversals": {"enabled": True, "trade_alert_ticker": None},
                }
            }
        }
        pairs = _build_usable_alert_pairs(profile, "MES1")

        assert ("REV", "MES1") in pairs

    def test_disabled_alert_type_not_in_pairs(self):
        """Disabled alert types should not appear in usable pairs."""
        from services.data_availability import _build_usable_alert_pairs

        profile = {
            "qualification": {
                "alert_types": {
                    "reversals": {"enabled": False, "trade_alert_ticker": "SPX"},
                }
            }
        }
        pairs = _build_usable_alert_pairs(profile, "MES1")

        assert ("REV", "SPX") not in pairs
        assert ("REV", "MES1") not in pairs

    def test_mixed_tickers_for_different_alert_types(self):
        """Different alert types can have different tickers."""
        from services.data_availability import _build_usable_alert_pairs

        profile = {
            "qualification": {
                "alert_types": {
                    "reversals": {"enabled": True, "trade_alert_ticker": "SPX"},
                    "death_cross": {"enabled": True, "trade_alert_ticker": "MES1"},
                    "golden_cross": {"enabled": True, "trade_alert_ticker": "MES1"},
                    "orb": {"enabled": True, "trade_alert_ticker": "SPX"},
                }
            }
        }
        pairs = _build_usable_alert_pairs(profile, "MES1")

        assert ("REV", "SPX") in pairs
        assert ("MAC", "MES1") in pairs
        assert ("ORB", "SPX") in pairs
        assert len(pairs) == 3  # REV, MAC, ORB (MAC appears once for both death/golden)
