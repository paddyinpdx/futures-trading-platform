"""
Unit tests for trading profile schemas.

Tests schema validation, backward compatibility, and type conversions.
"""

from schemas.trading_profiles import (
    AlertTypeConfig,
    AlertTypesSettings,
    QualificationSettings,
    ProfileSettings,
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
            position={"ticker": "SPX", "quantity": 1},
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
