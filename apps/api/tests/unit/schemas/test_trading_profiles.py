"""
Unit tests for trading profile schemas.

Tests schema validation, backward compatibility, and type conversions.

Note: ExitCondition has been removed. stop_loss is now a simple float (points from entry).
Sign convention: negative = against the trade (loss side), positive = profit protection.
"""

import pytest
from pydantic import ValidationError

from schemas.trading_profiles import (
    AlertTypeConfig,
    AlertTypesSettings,
    QualificationSettings,
    ProfileSettings,
    ScaleOutTarget,
    ScaleOutSettings,
    ExitSettings,
    TimeWindow,
)


class TestTimeWindow:
    """Tests for TimeWindow schema with enabled field."""

    def test_default_enabled(self):
        """TimeWindow should default enabled=True."""
        w = TimeWindow(start="06:30", end="13:00")

        assert w.enabled is True
        assert w.start == "06:30"
        assert w.end == "13:00"

    def test_explicit_disabled(self):
        """Should accept enabled=False."""
        w = TimeWindow(enabled=False, start="06:30", end="09:00")

        assert w.enabled is False

    def test_backward_compat_no_enabled_field(self):
        """Old JSONB without enabled field should default to True."""
        w = TimeWindow(**{"start": "07:00", "end": "12:00"})

        assert w.enabled is True

    def test_with_label(self):
        """Should accept optional label."""
        w = TimeWindow(start="06:30", end="09:00", label="Morning session")

        assert w.label == "Morning session"

    def test_serialization_roundtrip(self):
        """TimeWindow should serialize and deserialize correctly."""
        original = TimeWindow(enabled=False, start="08:00", end="10:30", label="Test")

        data = original.model_dump()
        restored = TimeWindow(**data)

        assert restored.enabled == original.enabled
        assert restored.start == original.start
        assert restored.end == original.end
        assert restored.label == original.label


class TestAlertTypeConfigWithWindows:
    """Tests for AlertTypeConfig with windows containing mixed enabled states."""

    def test_windows_with_mixed_enabled(self):
        """Windows with mixed enabled/disabled should all persist."""
        config = AlertTypeConfig(
            enabled=True,
            allowed_windows=[
                TimeWindow(enabled=True, start="06:30", end="09:00"),
                TimeWindow(enabled=False, start="11:00", end="12:30"),
            ],
        )

        assert len(config.allowed_windows) == 2
        assert config.allowed_windows[0].enabled is True
        assert config.allowed_windows[1].enabled is False

    def test_windows_roundtrip(self):
        """AlertTypeConfig with windows should serialize and deserialize."""
        original = AlertTypeConfig(
            enabled=True,
            allowed_windows=[
                TimeWindow(enabled=True, start="06:30", end="09:00"),
                TimeWindow(enabled=False, start="11:00", end="12:30"),
            ],
        )

        data = original.model_dump()
        restored = AlertTypeConfig(**data)

        assert len(restored.allowed_windows) == 2
        assert restored.allowed_windows[0].enabled is True
        assert restored.allowed_windows[1].enabled is False
        assert restored.allowed_windows[1].start == "11:00"


class TestAlertTypeConfig:
    """Tests for AlertTypeConfig schema."""

    def test_default_values(self):
        """Default config should be enabled."""
        config = AlertTypeConfig()

        assert config.enabled is True

    def test_explicit_values(self):
        """Should accept explicit enabled value."""
        config = AlertTypeConfig(enabled=False)

        assert config.enabled is False

    def test_extra_fields_ignored(self):
        """Stale fields like trade_alert_ticker should be silently ignored."""
        config = AlertTypeConfig(enabled=True, trade_alert_ticker="SPX")

        assert config.enabled is True
        assert not hasattr(config, "trade_alert_ticker")


class TestAlertTypesSettings:
    """Tests for AlertTypesSettings schema with backward compatibility."""

    def test_default_values(self):
        """Default settings should have expected values - only reversals enabled."""
        settings = AlertTypesSettings()

        assert settings.rev.enabled is True
        assert settings.mac.enabled is False  # Disabled by default
        assert settings.orb.enabled is False  # ORB disabled by default

    def test_backward_compat_boolean_true(self):
        """Should accept boolean True and convert to AlertTypeConfig."""
        settings = AlertTypesSettings(rev=True)

        assert isinstance(settings.rev, AlertTypeConfig)
        assert settings.rev.enabled is True

    def test_backward_compat_boolean_false(self):
        """Should accept boolean False and convert to AlertTypeConfig."""
        settings = AlertTypesSettings(mac=False)

        assert isinstance(settings.mac, AlertTypeConfig)
        assert settings.mac.enabled is False

    def test_new_format(self):
        """Should accept object format."""
        settings = AlertTypesSettings(
            rev=AlertTypeConfig(enabled=True),
            mac=AlertTypeConfig(enabled=True),
        )

        assert settings.rev.enabled is True
        assert settings.mac.enabled is True

    def test_mixed_old_and_new_format(self):
        """Should handle mix of boolean and object formats."""
        settings = AlertTypesSettings(
            rev=True,  # Old format
            mac=AlertTypeConfig(enabled=True),  # New
        )

        assert settings.rev.enabled is True
        assert settings.mac.enabled is True

    def test_dict_format_conversion(self):
        """Should accept dict format (from JSON parsing)."""
        settings = AlertTypesSettings(rev={"enabled": True})

        assert settings.rev.enabled is True

    def test_stale_trade_alert_ticker_ignored(self):
        """Old JSONB with trade_alert_ticker key should be silently dropped."""
        settings = AlertTypesSettings(rev={"enabled": True, "trade_alert_ticker": "SPX"})

        assert settings.rev.enabled is True
        assert not hasattr(settings.rev, "trade_alert_ticker")

    def test_serialization_roundtrip(self):
        """Settings should serialize and deserialize correctly."""
        original = AlertTypesSettings(
            rev=AlertTypeConfig(enabled=True),
            mac=AlertTypeConfig(enabled=False),
        )

        # Serialize to dict
        data = original.model_dump()

        # Deserialize back
        restored = AlertTypesSettings(**data)

        assert restored.rev.enabled == original.rev.enabled
        assert restored.mac.enabled == original.mac.enabled


class TestQualificationSettings:
    """Tests for QualificationSettings with alert_types."""

    def test_default_alert_types(self):
        """Qualification settings should have default alert types."""
        settings = QualificationSettings()

        assert settings.alert_types.rev.enabled is True
        assert settings.alert_types.orb.enabled is False

    def test_alert_types_with_config(self):
        """Should support alert types with config objects."""
        settings = QualificationSettings(
            alert_types=AlertTypesSettings(
                rev=AlertTypeConfig(enabled=True),
            ),
        )

        assert settings.alert_types.rev.enabled is True


class TestProfileSettingsIntegration:
    """Integration tests for full profile settings structure."""

    def test_full_profile_with_alert_types(self):
        """Full profile should support alert type configuration."""
        settings = ProfileSettings(
            position={"ticker": "MES", "quantity": 2},
            qualification={
                "alert_types": {
                    "rev": {"enabled": True},
                    "mac": {"enabled": True},
                    "orb": {"enabled": False},
                },
            },
            management={
                "max_open_trades": 3,
                "exit_settings": {
                    "stop_loss_points": 10.0,  # Points against trade
                },
            },
        )

        assert settings.position.ticker == "MES"
        assert settings.qualification.alert_types.rev.enabled is True
        assert settings.qualification.alert_types.mac.enabled is True
        assert settings.qualification.alert_types.orb.enabled is False

    def test_backward_compat_full_profile(self):
        """Profile with old boolean alert_types format should still work."""
        settings = ProfileSettings(
            position={"ticker": "MES", "quantity": 1},
            qualification={
                "alert_types": {
                    "rev": True,
                    "mac": True,
                    "orb": False,
                },
            },
            management={
                "max_open_trades": 3,
                "exit_settings": {
                    "stop_loss_points": 10.0,  # Points against trade
                },
            },
        )

        assert settings.qualification.alert_types.rev.enabled is True

    def test_stale_trade_alert_ticker_in_profile(self):
        """Profile with stale trade_alert_ticker in JSONB should load without error."""
        settings = ProfileSettings(
            position={"ticker": "MES", "quantity": 2},
            qualification={
                "alert_types": {
                    "rev": {"enabled": True, "trade_alert_ticker": "SPX"},
                    "hls": {"enabled": True, "trade_alert_ticker": "MES"},
                },
            },
            management={
                "max_open_trades": 3,
                "exit_settings": {
                    "stop_loss_points": 10.0,
                },
            },
        )

        assert settings.qualification.alert_types.rev.enabled is True
        assert settings.qualification.alert_types.hls.enabled is True


# =============================================================================
# Scale-Out Settings Tests
# =============================================================================


class TestScaleOutTarget:
    """Tests for ScaleOutTarget schema."""

    def test_valid_target(self):
        """Valid target should work."""
        target = ScaleOutTarget(points=10.0, quantity=5)

        assert target.points == 10.0
        assert target.quantity == 5

    def test_points_must_be_positive(self):
        """Points must be >= 1."""
        with pytest.raises(ValidationError):
            ScaleOutTarget(points=0.5, quantity=5)  # < 1

    def test_quantity_cannot_be_negative(self):
        """Quantity must be >= 0."""
        with pytest.raises(ValidationError):
            ScaleOutTarget(points=10.0, quantity=-1)

    def test_quantity_zero_allowed(self):
        """Quantity=0 is allowed (means skip this target)."""
        target = ScaleOutTarget(points=10.0, quantity=0)
        assert target.quantity == 0

    def test_points_as_int(self):
        """Integer points should be converted to float."""
        target = ScaleOutTarget(points=10, quantity=5)
        assert target.points == 10.0


class TestScaleOutSettings:
    """Tests for ScaleOutSettings schema (purely for profit targets, no stop_loss)."""

    def test_default_disabled(self):
        """Default should be disabled with empty targets."""
        settings = ScaleOutSettings()

        assert settings.enabled is False
        assert settings.targets == []
        assert settings.tighter_stop_trigger is None

    def test_valid_settings(self):
        """Valid scale-out settings should work."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[
                ScaleOutTarget(points=10.0, quantity=5),
                ScaleOutTarget(points=20.0, quantity=5),
            ],
            tighter_stop_trigger=20.0,
        )

        assert settings.enabled is True
        assert len(settings.targets) == 2
        assert settings.targets[0].points == 10.0
        assert settings.targets[1].points == 20.0
        assert settings.tighter_stop_trigger == 20.0

    def test_tighter_stop_trigger_optional(self):
        """Tighter stop trigger can be None."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[ScaleOutTarget(points=10.0, quantity=5)],
            tighter_stop_trigger=None,
        )

        assert settings.tighter_stop_trigger is None

    def test_tighter_stop_trigger_must_be_positive_if_set(self):
        """If set, tighter stop trigger must be >= 1."""
        with pytest.raises(ValidationError):
            ScaleOutSettings(
                enabled=True,
                targets=[],
                tighter_stop_trigger=0.5,
            )

    def test_from_dict(self):
        """Should parse from dictionary (JSON/YAML)."""
        data = {
            "enabled": True,
            "targets": [
                {"points": 10, "quantity": 5},
                {"points": 20, "quantity": 5},
            ],
            "tighter_stop_trigger": 20,
        }

        settings = ScaleOutSettings(**data)

        assert settings.enabled is True
        assert len(settings.targets) == 2
        assert settings.tighter_stop_trigger == 20.0

    def test_migrates_runner_breakeven_trigger(self):
        """Old runner_breakeven_trigger key should be migrated to tighter_stop_trigger."""
        data = {
            "enabled": True,
            "targets": [],
            "runner_breakeven_trigger": 20,
        }

        settings = ScaleOutSettings(**data)

        assert settings.tighter_stop_trigger == 20.0


class TestExitSettingsWithScaleOut:
    """Tests for ExitSettings with scale_out."""

    def test_exit_settings_with_float_stop_loss(self):
        """Exit settings with stop_loss_points should work."""
        settings = ExitSettings(
            stop_loss_points=10.0,  # Always positive, points against trade
        )

        assert settings.stop_loss_points == 10.0
        assert settings.scale_out is None

    def test_exit_settings_with_scale_out(self):
        """Exit settings with scale_out should work."""
        settings = ExitSettings(
            stop_loss_points=10.0,
            scale_out=ScaleOutSettings(
                enabled=True,
                targets=[
                    ScaleOutTarget(points=10.0, quantity=5),
                    ScaleOutTarget(points=20.0, quantity=5),
                ],
                tighter_stop_trigger=20.0,
            ),
        )

        assert settings.stop_loss_points == 10.0
        assert settings.scale_out is not None
        assert settings.scale_out.enabled is True
        assert len(settings.scale_out.targets) == 2

    def test_from_nested_dict(self):
        """Should parse full exit settings from nested dict."""
        data = {
            "stop_loss_points": 10.0,  # Points against trade
            "scale_out": {
                "enabled": True,
                "targets": [
                    {"points": 10, "quantity": 5},
                    {"points": 20, "quantity": 5},
                ],
                "tighter_stop_trigger": 20,
            },
        }

        settings = ExitSettings(**data)

        assert settings.stop_loss_points == 10.0
        assert settings.scale_out.enabled is True
        assert len(settings.scale_out.targets) == 2

    def test_serialization_roundtrip(self):
        """Exit settings with scale_out should serialize and deserialize."""
        original = ExitSettings(
            stop_loss_points=10.0,
            scale_out=ScaleOutSettings(
                enabled=True,
                targets=[ScaleOutTarget(points=10.0, quantity=5)],
                tighter_stop_trigger=10.0,
            ),
        )

        # Serialize
        data = original.model_dump()

        # Deserialize
        restored = ExitSettings(**data)

        assert restored.stop_loss_points == original.stop_loss_points
        assert restored.scale_out.enabled == original.scale_out.enabled
        assert restored.scale_out.targets[0].points == original.scale_out.targets[0].points
        assert restored.scale_out.tighter_stop_trigger == original.scale_out.tighter_stop_trigger


# =============================================================================
# Level Reversal Strategy Tests
# =============================================================================


class TestHLSExitTarget:
    """Tests for HLSExitTarget schema."""

    def test_valid_target(self):
        """Valid target with percentage should work."""
        from schemas.trading_profiles import HLSExitTarget

        target = HLSExitTarget(points=10.0, quantity_pct=50)

        assert target.points == 10.0
        assert target.quantity_pct == 50

    def test_percentage_must_be_1_to_100(self):
        """Percentage must be between 1 and 100."""
        from schemas.trading_profiles import HLSExitTarget

        with pytest.raises(ValidationError):
            HLSExitTarget(points=10.0, quantity_pct=0)

        with pytest.raises(ValidationError):
            HLSExitTarget(points=10.0, quantity_pct=101)

    def test_points_must_be_positive(self):
        """Points must be >= 1."""
        from schemas.trading_profiles import HLSExitTarget

        with pytest.raises(ValidationError):
            HLSExitTarget(points=0.5, quantity_pct=50)


class TestHLSExitStrategy:
    """Tests for HLSExitStrategy schema with backtest-optimized defaults."""

    def test_backtest_optimized_defaults(self):
        """Default values should match backtest-optimized settings: 10/50%, 20/50%."""
        from schemas.trading_profiles import HLSExitStrategy

        strategy = HLSExitStrategy()

        # Backtest-optimized: 50% at +10, 50% at +20
        assert len(strategy.targets) == 2
        assert strategy.targets[0].points == 10.0
        assert strategy.targets[0].quantity_pct == 50
        assert strategy.targets[1].points == 20.0
        assert strategy.targets[1].quantity_pct == 50

        # Tighter stop at +20, stop at -10
        assert strategy.tighter_stop_trigger == 20.0
        assert strategy.stop_loss_points == 10.0

    def test_percentages_sum_to_100(self):
        """Default targets should sum to 100%."""
        from schemas.trading_profiles import HLSExitStrategy

        strategy = HLSExitStrategy()

        total_pct = sum(t.quantity_pct for t in strategy.targets)
        assert total_pct == 100

    def test_custom_targets(self):
        """Should accept custom target configuration."""
        from schemas.trading_profiles import HLSExitStrategy, HLSExitTarget

        strategy = HLSExitStrategy(
            targets=[
                HLSExitTarget(points=5.0, quantity_pct=33),
                HLSExitTarget(points=10.0, quantity_pct=33),
                HLSExitTarget(points=15.0, quantity_pct=34),
            ],
            tighter_stop_trigger=15.0,
            stop_loss_points=5.0,
        )

        assert len(strategy.targets) == 3
        assert sum(t.quantity_pct for t in strategy.targets) == 100


class TestHLSStrategySettings:
    """Tests for complete HLS strategy settings."""

    def test_default_detection_settings(self):
        """Default detection settings should be sensible."""
        from schemas.trading_profiles import HLSStrategySettings

        settings = HLSStrategySettings()

        # levels moved to alert_types.hls.levels — only tuning params here
        assert settings.min_travel_points == 20.0
        assert settings.touch_threshold_points == 0.5

    def test_exit_strategy_included(self):
        """Exit strategy should be included with defaults."""
        from schemas.trading_profiles import HLSStrategySettings

        settings = HLSStrategySettings()

        assert settings.exit_strategy is not None
        assert len(settings.exit_strategy.targets) == 2

    def test_from_dict(self):
        """Should parse from dictionary (JSON/YAML)."""
        from schemas.trading_profiles import HLSStrategySettings

        data = {
            "min_travel_points": 25,
            "exit_strategy": {
                "targets": [
                    {"points": 10, "quantity_pct": 100},
                ],
                "stop_loss_points": 8,
            },
        }

        settings = HLSStrategySettings(**data)

        assert settings.min_travel_points == 25.0
        assert len(settings.exit_strategy.targets) == 1
        assert (
            settings.exit_strategy.targets[0].quantity_pct == 100
        )  # Single contract: 100% at first target


class TestProfileSettingsWithHLS:
    """Integration tests for ProfileSettings with HLS strategy."""

    def test_profile_has_hls_strategy_by_default(self):
        """Profile should include hls_strategy with defaults."""
        settings = ProfileSettings(
            position={"ticker": "MES", "quantity": 10},
            qualification={},
            management={
                "max_open_trades": 3,
                "exit_settings": {
                    "stop_loss_points": 10.0,  # Points against trade
                },
            },
        )

        # HLS strategy with defaults should be present
        assert settings.hls_strategy is not None
        assert len(settings.hls_strategy.exit_strategy.targets) == 2
        assert settings.hls_strategy.exit_strategy.targets[0].points == 10.0

    def test_full_profile_with_hls_enabled(self):
        """Full profile with HLS enabled in alert_types."""
        settings = ProfileSettings(
            position={"ticker": "MES", "quantity": 10},
            qualification={
                "alert_types": {
                    "rev": {"enabled": True},
                    "hls": {"enabled": True},
                },
            },
            management={
                "max_open_trades": 3,
                "exit_settings": {
                    "stop_loss_points": 10.0,  # Points against trade
                },
            },
        )

        # HLS enabled in alert_types with default levels
        assert settings.qualification.alert_types.hls.enabled is True
        assert "prior_rth_high" in settings.qualification.alert_types.hls.levels

        # Strategy settings with defaults (tuning params only, no levels)
        assert settings.hls_strategy.min_travel_points == 20.0
        assert settings.hls_strategy.exit_strategy.stop_loss_points == 10.0

    def test_hls_with_custom_levels(self):
        """HLS alert type config can specify custom level selection."""
        settings = ProfileSettings(
            position={"ticker": "MES", "quantity": 1},
            qualification={
                "alert_types": {
                    "rev": {"enabled": True},
                    "hls": {
                        "enabled": True,
                        "levels": ["prior_rth_high", "prior_rth_low"],
                    },
                },
            },
            management={
                "max_open_trades": 3,
                "exit_settings": {"stop_loss_points": 10.0},
            },
        )

        assert settings.qualification.alert_types.hls.levels == [
            "prior_rth_high",
            "prior_rth_low",
        ]

    def test_serialization_roundtrip(self):
        """Profile with HLS should serialize and deserialize correctly."""
        from schemas.trading_profiles import (
            HLSStrategySettings,
            HLSExitStrategy,
        )

        original = ProfileSettings(
            position={"ticker": "MES", "quantity": 1},
            qualification={
                "alert_types": {
                    "rev": {"enabled": True},
                    "hls": {
                        "enabled": True,
                        "levels": ["prior_rth_high", "prior_rth_low"],
                    },
                },
            },
            management={
                "max_open_trades": 3,
                "exit_settings": {
                    "stop_loss_points": 10.0,  # Points against trade
                },
            },
            hls_strategy=HLSStrategySettings(
                exit_strategy=HLSExitStrategy(
                    stop_loss_points=8.0,
                ),
            ),
        )

        # Serialize
        data = original.model_dump()

        # Deserialize
        restored = ProfileSettings(**data)

        assert restored.qualification.alert_types.hls.levels == ["prior_rth_high", "prior_rth_low"]
        assert (
            restored.hls_strategy.exit_strategy.stop_loss_points
            == original.hls_strategy.exit_strategy.stop_loss_points
        )
