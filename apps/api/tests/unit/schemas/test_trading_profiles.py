"""
Unit tests for trading profile schemas.

Tests schema validation, backward compatibility, and type conversions.
"""

from schemas.trading_profiles import (
    AlertTypeConfig,
    AlertTypesSettings,
    QualificationSettings,
    ProfileSettings,
    RemainderSettings,
    TimeWindow,
    TradeGatesSettings,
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
        """Default settings — only fvgrev enabled."""
        settings = AlertTypesSettings()

        assert settings.fvgrev.enabled is True
        assert settings.bbrev.enabled is False
        assert settings.pwr.enabled is False

    def test_backward_compat_boolean_true(self):
        """Should accept boolean True and convert to AlertTypeConfig."""
        settings = AlertTypesSettings(pwr=True)

        assert isinstance(settings.pwr, AlertTypeConfig)
        assert settings.pwr.enabled is True

    def test_backward_compat_boolean_false(self):
        """Should accept boolean False and convert to AlertTypeConfig."""
        settings = AlertTypesSettings(fvgrev=False, pwr=True)

        assert settings.fvgrev.enabled is False

    def test_dict_format_conversion(self):
        """Should accept dict format (from JSON parsing)."""
        settings = AlertTypesSettings(pwr={"enabled": True})

        assert settings.pwr.enabled is True

    def test_serialization_roundtrip(self):
        """Settings should serialize and deserialize correctly."""
        original = AlertTypesSettings(
            fvgrev={"enabled": True},
            pwr={"enabled": False},
        )

        data = original.model_dump()
        restored = AlertTypesSettings(**data)

        assert restored.fvgrev.enabled == original.fvgrev.enabled
        assert restored.pwr.enabled == original.pwr.enabled


class TestPowerAlertTypeDefaults:
    """PWR is the only power-move.pine source configurable on a profile.

    PIN, VREV, RCLM are TTS-only (see TTS_ONLY_SOURCES) — the profile schema
    has no fields for them, and legacy JSONB with those keys drops them silently
    via strip_removed_alert_types.
    """

    def test_pwr_default_disabled(self):
        """PWR defaults disabled — opt-in trade-alert path."""
        s = AlertTypesSettings()
        assert s.pwr.enabled is False
        assert isinstance(s.pwr, AlertTypeConfig)

    def test_pwr_only_profile_validates(self):
        """A profile with ONLY pwr enabled satisfies at_least_one_enabled."""
        s = AlertTypesSettings(
            fvgrev={"enabled": False},
            pwr={"enabled": True},
        )
        assert s.pwr.enabled is True
        assert s.fvgrev.enabled is False

    def test_removed_alert_type_keys_silently_dropped(self):
        """Legacy JSONB with rev/mac/pin/vrev/rclm keys loads cleanly."""
        raw = {
            "fvgrev": {"enabled": True},
            "rev": {"enabled": True},
            "mac": {"enabled": True},
            "pin": {"enabled": True},
            "vrev": {"enabled": True},
            "rclm": {"enabled": False},
        }
        s = AlertTypesSettings.model_validate(raw)
        assert s.fvgrev.enabled is True
        # all removed keys are stripped before validation; no such attrs
        assert not hasattr(s, "rev")
        assert not hasattr(s, "mac")
        assert not hasattr(s, "pin")
        assert not hasattr(s, "vrev")
        assert not hasattr(s, "rclm")

    def test_no_alert_types_enabled_raises(self):
        """All-disabled raises (validator enforces at-least-one-enabled)."""
        import pytest

        with pytest.raises(ValueError, match="At least one alert type"):
            AlertTypesSettings(
                fvgrev={"enabled": False},
                pwr={"enabled": False},
            )

    def test_pwr_accepts_dict(self):
        """Dict format works (matches DB JSONB load path)."""
        s = AlertTypesSettings(fvgrev=False, pwr={"enabled": True, "allowed_windows": []})
        assert s.pwr.enabled is True
        assert s.pwr.allowed_windows == []


class TestFvgrevPowerDcExitFlag:
    """FVGREVAlertTypeConfig.power_dc_exit_enabled flag."""

    def test_default_false(self):
        """Defaults to False — opt-in only after backtest validation."""
        from schemas.trading_profiles import FVGREVAlertTypeConfig

        cfg = FVGREVAlertTypeConfig()
        assert cfg.power_dc_exit_enabled is False

    def test_can_enable(self):
        """Profile can opt in by setting True."""
        from schemas.trading_profiles import FVGREVAlertTypeConfig

        cfg = FVGREVAlertTypeConfig(power_dc_exit_enabled=True)
        assert cfg.power_dc_exit_enabled is True

    def test_serialization_includes_flag(self):
        """Roundtrip preserves power_dc_exit_enabled."""
        from schemas.trading_profiles import FVGREVAlertTypeConfig

        original = FVGREVAlertTypeConfig(enabled=True, power_dc_exit_enabled=True)
        restored = FVGREVAlertTypeConfig(**original.model_dump())
        assert restored.power_dc_exit_enabled is True

    def test_stored_rev_dc_exit_enabled_silently_dropped(self):
        """Legacy JSONB with rev_dc_exit_enabled is silently stripped."""
        from schemas.trading_profiles import FVGREVAlertTypeConfig

        cfg = FVGREVAlertTypeConfig.model_validate({"enabled": True, "rev_dc_exit_enabled": False})
        assert not hasattr(cfg, "rev_dc_exit_enabled")


class TestQualificationSettings:
    """Tests for QualificationSettings with alert_types."""

    def test_default_alert_types(self):
        """Qualification settings should have default alert types."""
        settings = QualificationSettings()

        assert settings.alert_types.fvgrev.enabled is True
        assert settings.alert_types.pwr.enabled is False


class TestProfileSettingsIntegration:
    """Integration tests for full profile settings structure."""

    def test_full_profile_with_alert_types(self):
        """Full profile should support alert type configuration."""
        settings = ProfileSettings(
            position={"ticker": "MES", "quantity": 2},
            qualification={
                "alert_types": {
                    "fvgrev": {"enabled": True},
                    "pwr": {"enabled": False},
                },
            },
            management={
                "max_open_contracts_rth": 3,
                "exit_settings": {
                    "stop_loss": {"initial": 10.0},
                },
            },
        )

        assert settings.position.ticker == "MES"
        assert settings.qualification.alert_types.fvgrev.enabled is True
        assert settings.qualification.alert_types.pwr.enabled is False

    def test_backward_compat_full_profile(self):
        """Profile with old boolean alert_types format should still work."""
        settings = ProfileSettings(
            position={"ticker": "MES", "quantity": 1},
            qualification={
                "alert_types": {
                    "fvgrev": True,
                    "pwr": False,
                },
            },
            management={
                "max_open_contracts_rth": 3,
                "exit_settings": {
                    "stop_loss": {"initial": 10.0},
                },
            },
        )

        assert settings.qualification.alert_types.fvgrev.enabled is True


class TestGateSettingsBackwardCompat:
    """Backward compatibility for gate key renames."""

    def test_old_gate_keys_silently_dropped(self):
        """Old profiles with removed gate keys should load without error.

        TradeGatesSettings has extra='ignore', so unknown keys are dropped.
        """
        gates = TradeGatesSettings.model_validate(
            {
                "opposing_conviction": {"enabled": True},
                "level_congestion": {"enabled": False},
            }
        )
        assert gates.level_congestion.enabled is False
        assert not hasattr(gates, "opposing_conviction")


class TestRemainderSettings:
    """Tests for RemainderSettings schema."""

    def test_remainder_quantity_none_means_all_remaining(self):
        """quantity=None should mean 'close all remaining contracts'."""
        r = RemainderSettings(enabled=True, points=100.0, quantity=None)
        assert r.quantity is None

    def test_remainder_quantity_exceeding_position_coerced_to_none(self):
        """remainder.quantity > position.quantity should be silently coerced to None."""
        profile = ProfileSettings.model_validate(
            {
                "position": {"ticker": "MNQ", "quantity": 8},
                "qualification": {},
                "management": {
                    "max_open_contracts_rth": 10,
                    "exit_settings": {
                        "stop_loss": {"initial": 20.0},
                        "take_profit": {
                            "remainder": {"enabled": True, "points": 100.0, "quantity": 20},
                        },
                    },
                },
            }
        )
        assert profile.management.exit_settings.take_profit.remainder.quantity is None
