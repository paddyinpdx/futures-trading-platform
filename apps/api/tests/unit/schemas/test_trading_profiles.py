"""
Unit tests for trading profile schemas.

Tests schema validation, backward compatibility, and type conversions.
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
    ExitCondition,
)


class TestAlertTypeConfig:
    """Tests for AlertTypeConfig schema."""

    def test_default_values(self):
        """Default config should be enabled with no ticker override."""
        config = AlertTypeConfig()

        assert config.enabled is True
        assert config.trade_alert_ticker is None

    def test_explicit_values(self):
        """Should accept explicit enabled and ticker values."""
        config = AlertTypeConfig(enabled=False, trade_alert_ticker="SPX")

        assert config.enabled is False
        assert config.trade_alert_ticker == "SPX"

    def test_null_ticker_allowed(self):
        """Null ticker should be allowed (means use position ticker)."""
        config = AlertTypeConfig(enabled=True, trade_alert_ticker=None)

        assert config.trade_alert_ticker is None


class TestAlertTypesSettings:
    """Tests for AlertTypesSettings schema with backward compatibility."""

    def test_default_values(self):
        """Default settings should have expected values - only reversals enabled."""
        settings = AlertTypesSettings()

        assert settings.reversals.enabled is True
        assert settings.death_cross.enabled is False  # Disabled by default
        assert settings.golden_cross.enabled is False  # Disabled by default
        assert settings.orb.enabled is False  # ORB disabled by default

    def test_backward_compat_boolean_true(self):
        """Should accept boolean True and convert to AlertTypeConfig."""
        settings = AlertTypesSettings(reversals=True)

        assert isinstance(settings.reversals, AlertTypeConfig)
        assert settings.reversals.enabled is True
        assert settings.reversals.trade_alert_ticker is None

    def test_backward_compat_boolean_false(self):
        """Should accept boolean False and convert to AlertTypeConfig."""
        settings = AlertTypesSettings(death_cross=False)

        assert isinstance(settings.death_cross, AlertTypeConfig)
        assert settings.death_cross.enabled is False
        assert settings.death_cross.trade_alert_ticker is None

    def test_new_format_with_ticker(self):
        """Should accept new object format with trade_alert_ticker."""
        settings = AlertTypesSettings(
            reversals=AlertTypeConfig(enabled=True, trade_alert_ticker="SPX"),
            death_cross=AlertTypeConfig(enabled=True, trade_alert_ticker="MES1"),
        )

        assert settings.reversals.enabled is True
        assert settings.reversals.trade_alert_ticker == "SPX"
        assert settings.death_cross.enabled is True
        assert settings.death_cross.trade_alert_ticker == "MES1"

    def test_mixed_old_and_new_format(self):
        """Should handle mix of boolean and object formats."""
        settings = AlertTypesSettings(
            reversals=True,  # Old format
            death_cross=AlertTypeConfig(enabled=True, trade_alert_ticker="SPX"),  # New
            golden_cross=False,  # Old format
        )

        assert settings.reversals.enabled is True
        assert settings.reversals.trade_alert_ticker is None
        assert settings.death_cross.enabled is True
        assert settings.death_cross.trade_alert_ticker == "SPX"
        assert settings.golden_cross.enabled is False

    def test_dict_format_conversion(self):
        """Should accept dict format (from JSON parsing)."""
        settings = AlertTypesSettings(reversals={"enabled": True, "trade_alert_ticker": "SPX"})

        assert settings.reversals.enabled is True
        assert settings.reversals.trade_alert_ticker == "SPX"

    def test_serialization_roundtrip(self):
        """Settings should serialize and deserialize correctly."""
        original = AlertTypesSettings(
            reversals=AlertTypeConfig(enabled=True, trade_alert_ticker="SPX"),
            death_cross=AlertTypeConfig(enabled=False, trade_alert_ticker=None),
        )

        # Serialize to dict
        data = original.model_dump()

        # Deserialize back
        restored = AlertTypesSettings(**data)

        assert restored.reversals.enabled == original.reversals.enabled
        assert restored.reversals.trade_alert_ticker == original.reversals.trade_alert_ticker
        assert restored.death_cross.enabled == original.death_cross.enabled


class TestQualificationSettings:
    """Tests for QualificationSettings with alert_types."""

    def test_default_alert_types(self):
        """Qualification settings with min_qualified_trade_alert_score should have default alert types."""
        settings = QualificationSettings(min_qualified_trade_alert_score=65)

        assert settings.alert_types.reversals.enabled is True
        assert settings.alert_types.orb.enabled is False

    def test_alert_types_with_tickers(self):
        """Should support alert types with custom tickers."""
        settings = QualificationSettings(
            min_qualified_trade_alert_score=70,
            alert_types=AlertTypesSettings(
                reversals=AlertTypeConfig(enabled=True, trade_alert_ticker="SPX"),
            ),
        )

        assert settings.min_qualified_trade_alert_score == 70
        assert settings.alert_types.reversals.trade_alert_ticker == "SPX"


class TestProfileSettingsIntegration:
    """Integration tests for full profile settings structure."""

    def test_full_profile_with_cross_ticker_alerts(self):
        """Full profile should support cross-ticker alert configuration."""
        settings = ProfileSettings(
            position={"ticker": "MES1", "quantity": 2},
            qualification={
                "min_qualified_trade_alert_score": 65,
                "alert_types": {
                    "reversals": {"enabled": True, "trade_alert_ticker": "SPX"},
                    "death_cross": {"enabled": True, "trade_alert_ticker": "MES1"},
                    "golden_cross": {"enabled": True, "trade_alert_ticker": "MES1"},
                    "orb": {"enabled": False, "trade_alert_ticker": None},
                },
            },
            management={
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
        )

        assert settings.position.ticker == "MES1"
        assert settings.qualification.alert_types.reversals.enabled is True
        assert settings.qualification.alert_types.reversals.trade_alert_ticker == "SPX"
        assert settings.qualification.alert_types.death_cross.trade_alert_ticker == "MES1"

    def test_backward_compat_full_profile(self):
        """Profile with old boolean alert_types format should still work."""
        settings = ProfileSettings(
            position={"ticker": "MES1", "quantity": 1},
            qualification={
                "min_qualified_trade_alert_score": 70,
                "alert_types": {
                    "reversals": True,
                    "death_cross": True,
                    "golden_cross": True,
                    "orb": False,
                },
            },
            management={
                "max_open_trades": 3,
                "exit_settings": {
                    "stop_loss": {
                        "watch_ticker": "SPX",
                        "points_from_entry": -10,
                        "zone_above": 2.0,
                        "zone_below": 2.0,
                    },
                },
            },
        )

        assert settings.qualification.alert_types.reversals.enabled is True
        assert settings.qualification.alert_types.reversals.trade_alert_ticker is None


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
    """Tests for ScaleOutSettings schema."""

    def test_default_disabled(self):
        """Default should be disabled with empty targets."""
        settings = ScaleOutSettings()

        assert settings.enabled is False
        assert settings.targets == []
        assert settings.runner_breakeven_trigger is None
        assert settings.stop_loss_points == 10.0

    def test_valid_settings(self):
        """Valid scale-out settings should work."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[
                ScaleOutTarget(points=10.0, quantity=5),
                ScaleOutTarget(points=20.0, quantity=5),
            ],
            runner_breakeven_trigger=20.0,
            stop_loss_points=10.0,
        )

        assert settings.enabled is True
        assert len(settings.targets) == 2
        assert settings.targets[0].points == 10.0
        assert settings.targets[1].points == 20.0
        assert settings.runner_breakeven_trigger == 20.0

    def test_stop_loss_must_be_positive(self):
        """Stop loss points must be >= 1."""
        with pytest.raises(ValidationError):
            ScaleOutSettings(
                enabled=True,
                targets=[],
                stop_loss_points=0.5,
            )

    def test_runner_be_trigger_optional(self):
        """Runner breakeven trigger can be None."""
        settings = ScaleOutSettings(
            enabled=True,
            targets=[ScaleOutTarget(points=10.0, quantity=5)],
            runner_breakeven_trigger=None,
        )

        assert settings.runner_breakeven_trigger is None

    def test_runner_be_trigger_must_be_positive_if_set(self):
        """If set, runner BE trigger must be >= 1."""
        with pytest.raises(ValidationError):
            ScaleOutSettings(
                enabled=True,
                targets=[],
                runner_breakeven_trigger=0.5,
            )

    def test_from_dict(self):
        """Should parse from dictionary (JSON/YAML)."""
        data = {
            "enabled": True,
            "targets": [
                {"points": 10, "quantity": 5},
                {"points": 20, "quantity": 5},
            ],
            "runner_breakeven_trigger": 20,
            "stop_loss_points": 15,
        }

        settings = ScaleOutSettings(**data)

        assert settings.enabled is True
        assert len(settings.targets) == 2
        assert settings.runner_breakeven_trigger == 20.0


class TestExitSettingsWithScaleOut:
    """Tests for ExitSettings with scale_out."""

    def test_exit_settings_without_scale_out(self):
        """Exit settings without scale_out should work."""
        settings = ExitSettings(
            stop_loss=ExitCondition(
                watch_ticker="MES1",
                points_from_entry=-10,
                zone_above=2.0,
                zone_below=2.0,
            ),
        )

        assert settings.scale_out is None

    def test_exit_settings_with_scale_out(self):
        """Exit settings with scale_out should work."""
        settings = ExitSettings(
            stop_loss=ExitCondition(
                watch_ticker="MES1",
                points_from_entry=-10,
                zone_above=2.0,
                zone_below=2.0,
            ),
            scale_out=ScaleOutSettings(
                enabled=True,
                targets=[
                    ScaleOutTarget(points=10.0, quantity=5),
                    ScaleOutTarget(points=20.0, quantity=5),
                ],
                runner_breakeven_trigger=20.0,
                stop_loss_points=10.0,
            ),
        )

        assert settings.scale_out is not None
        assert settings.scale_out.enabled is True
        assert len(settings.scale_out.targets) == 2

    def test_from_nested_dict(self):
        """Should parse full exit settings from nested dict."""
        data = {
            "stop_loss": {
                "watch_ticker": "MES1",
                "points_from_entry": -10,
                "zone_above": 2.0,
                "zone_below": 2.0,
            },
            "scale_out": {
                "enabled": True,
                "targets": [
                    {"points": 10, "quantity": 5},
                    {"points": 20, "quantity": 5},
                ],
                "runner_breakeven_trigger": 20,
                "stop_loss_points": 10,
            },
        }

        settings = ExitSettings(**data)

        assert settings.scale_out.enabled is True
        assert len(settings.scale_out.targets) == 2

    def test_serialization_roundtrip(self):
        """Exit settings with scale_out should serialize and deserialize."""
        original = ExitSettings(
            stop_loss=ExitCondition(
                watch_ticker="MES1",
                points_from_entry=-10,
            ),
            scale_out=ScaleOutSettings(
                enabled=True,
                targets=[ScaleOutTarget(points=10.0, quantity=5)],
                runner_breakeven_trigger=10.0,
            ),
        )

        # Serialize
        data = original.model_dump()

        # Deserialize
        restored = ExitSettings(**data)

        assert restored.scale_out.enabled == original.scale_out.enabled
        assert restored.scale_out.targets[0].points == original.scale_out.targets[0].points
        assert (
            restored.scale_out.runner_breakeven_trigger
            == original.scale_out.runner_breakeven_trigger
        )


# =============================================================================
# Level Reversal Strategy Tests
# =============================================================================


class TestLevelReversalExitTarget:
    """Tests for LevelReversalExitTarget schema."""

    def test_valid_target(self):
        """Valid target with percentage should work."""
        from schemas.trading_profiles import LevelReversalExitTarget

        target = LevelReversalExitTarget(points=10.0, quantity_pct=50)

        assert target.points == 10.0
        assert target.quantity_pct == 50

    def test_percentage_must_be_1_to_100(self):
        """Percentage must be between 1 and 100."""
        from schemas.trading_profiles import LevelReversalExitTarget

        with pytest.raises(ValidationError):
            LevelReversalExitTarget(points=10.0, quantity_pct=0)

        with pytest.raises(ValidationError):
            LevelReversalExitTarget(points=10.0, quantity_pct=101)

    def test_points_must_be_positive(self):
        """Points must be >= 1."""
        from schemas.trading_profiles import LevelReversalExitTarget

        with pytest.raises(ValidationError):
            LevelReversalExitTarget(points=0.5, quantity_pct=50)


class TestLevelReversalExitStrategy:
    """Tests for LevelReversalExitStrategy schema with backtest-optimized defaults."""

    def test_backtest_optimized_defaults(self):
        """Default values should match backtest-optimized settings: 10/50%, 20/50%."""
        from schemas.trading_profiles import LevelReversalExitStrategy

        strategy = LevelReversalExitStrategy()

        # Backtest-optimized: 50% at +10, 50% at +20
        assert len(strategy.targets) == 2
        assert strategy.targets[0].points == 10.0
        assert strategy.targets[0].quantity_pct == 50
        assert strategy.targets[1].points == 20.0
        assert strategy.targets[1].quantity_pct == 50

        # Runner BE at +20, stop at -10
        assert strategy.runner_breakeven_trigger == 20.0
        assert strategy.stop_loss_points == 10.0

    def test_percentages_sum_to_100(self):
        """Default targets should sum to 100%."""
        from schemas.trading_profiles import LevelReversalExitStrategy

        strategy = LevelReversalExitStrategy()

        total_pct = sum(t.quantity_pct for t in strategy.targets)
        assert total_pct == 100

    def test_custom_targets(self):
        """Should accept custom target configuration."""
        from schemas.trading_profiles import LevelReversalExitStrategy, LevelReversalExitTarget

        strategy = LevelReversalExitStrategy(
            targets=[
                LevelReversalExitTarget(points=5.0, quantity_pct=33),
                LevelReversalExitTarget(points=10.0, quantity_pct=33),
                LevelReversalExitTarget(points=15.0, quantity_pct=34),
            ],
            runner_breakeven_trigger=15.0,
            stop_loss_points=5.0,
        )

        assert len(strategy.targets) == 3
        assert sum(t.quantity_pct for t in strategy.targets) == 100


class TestLevelReversalStrategySettings:
    """Tests for complete level reversal strategy settings."""

    def test_default_detection_settings(self):
        """Default detection settings should be sensible."""
        from schemas.trading_profiles import LevelReversalStrategySettings

        settings = LevelReversalStrategySettings()

        assert settings.levels == ["PrevHigh", "PrevLow", "PriorRTHHigh", "PriorRTHLow"]
        assert settings.min_travel_points == 20.0
        assert settings.touch_threshold_points == 0.5
        assert settings.raw_score == 75

    def test_exit_strategy_included(self):
        """Exit strategy should be included with defaults."""
        from schemas.trading_profiles import LevelReversalStrategySettings

        settings = LevelReversalStrategySettings()

        assert settings.exit_strategy is not None
        assert len(settings.exit_strategy.targets) == 2

    def test_from_dict(self):
        """Should parse from dictionary (JSON/YAML)."""
        from schemas.trading_profiles import LevelReversalStrategySettings

        data = {
            "levels": ["PrevHigh", "PrevLow"],
            "min_travel_points": 25,
            "exit_strategy": {
                "targets": [
                    {"points": 10, "quantity_pct": 100},
                ],
                "stop_loss_points": 8,
            },
        }

        settings = LevelReversalStrategySettings(**data)

        assert settings.levels == ["PrevHigh", "PrevLow"]
        assert settings.min_travel_points == 25.0
        assert len(settings.exit_strategy.targets) == 1
        assert (
            settings.exit_strategy.targets[0].quantity_pct == 100
        )  # Single contract: 100% at first target


class TestProfileSettingsWithLevelReversal:
    """Integration tests for ProfileSettings with level reversal strategy."""

    def test_profile_has_level_reversal_strategy_by_default(self):
        """Profile should include level_reversal_strategy with defaults."""
        settings = ProfileSettings(
            position={"ticker": "MES1", "quantity": 10},
            qualification={"min_qualified_trade_alert_score": 65},
            management={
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
        )

        # Level reversal strategy with defaults should be present
        assert settings.level_reversal_strategy is not None
        assert len(settings.level_reversal_strategy.exit_strategy.targets) == 2
        assert settings.level_reversal_strategy.exit_strategy.targets[0].points == 10.0

    def test_full_profile_with_level_reversal_enabled(self):
        """Full profile with level reversal enabled in alert_types."""
        settings = ProfileSettings(
            position={"ticker": "MES1", "quantity": 10},
            qualification={
                "min_qualified_trade_alert_score": 65,
                "alert_types": {
                    "reversals": {"enabled": True, "trade_alert_ticker": "SPX"},
                    "level_reversal": {"enabled": True, "trade_alert_ticker": "SPX"},
                },
            },
            management={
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
        )

        # Level reversal enabled in alert_types
        assert settings.qualification.alert_types.level_reversal.enabled is True

        # Strategy settings with defaults
        assert settings.level_reversal_strategy.min_travel_points == 20.0
        assert settings.level_reversal_strategy.exit_strategy.stop_loss_points == 10.0

    def test_serialization_roundtrip(self):
        """Profile with level reversal should serialize and deserialize correctly."""
        from schemas.trading_profiles import (
            LevelReversalStrategySettings,
            LevelReversalExitStrategy,
        )

        original = ProfileSettings(
            position={"ticker": "MES1", "quantity": 1},
            qualification={"min_qualified_trade_alert_score": 70},
            management={
                "max_open_trades": 3,
                "exit_settings": {
                    "stop_loss": {
                        "watch_ticker": "MES1",
                        "points_from_entry": -10,
                    },
                },
            },
            level_reversal_strategy=LevelReversalStrategySettings(
                levels=["PrevHigh", "PrevLow"],
                exit_strategy=LevelReversalExitStrategy(
                    stop_loss_points=8.0,
                ),
            ),
        )

        # Serialize
        data = original.model_dump()

        # Deserialize
        restored = ProfileSettings(**data)

        assert restored.level_reversal_strategy.levels == original.level_reversal_strategy.levels
        assert (
            restored.level_reversal_strategy.exit_strategy.stop_loss_points
            == original.level_reversal_strategy.exit_strategy.stop_loss_points
        )
