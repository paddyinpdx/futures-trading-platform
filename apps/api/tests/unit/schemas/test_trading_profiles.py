"""
Unit tests for trading profile schemas.

Tests schema validation, backward compatibility, and type conversions.

Note: ExitCondition has been removed. stop_loss is now a simple float (points from entry).
Sign convention: negative = against the trade (loss side), positive = profit protection.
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
        """Default settings should have expected values - only reversals enabled."""
        settings = AlertTypesSettings()

        assert settings.rev.enabled is True
        assert settings.fvgrev.enabled is False  # Disabled by default

    def test_backward_compat_boolean_true(self):
        """Should accept boolean True and convert to AlertTypeConfig."""
        settings = AlertTypesSettings(rev=True)

        assert isinstance(settings.rev, AlertTypeConfig)
        assert settings.rev.enabled is True

    def test_backward_compat_boolean_false(self):
        """Should accept boolean False and convert to AlertTypeConfig."""
        settings = AlertTypesSettings(fvgrev=False)

        assert isinstance(settings.fvgrev, AlertTypeConfig)
        assert settings.fvgrev.enabled is False

    def test_new_format(self):
        """Should accept object format."""
        settings = AlertTypesSettings(
            rev=AlertTypeConfig(enabled=True),
            fvgrev=AlertTypeConfig(enabled=True),
        )

        assert settings.rev.enabled is True
        assert settings.fvgrev.enabled is True

    def test_mixed_old_and_new_format(self):
        """Should handle mix of boolean and object formats."""
        settings = AlertTypesSettings(
            rev=True,  # Old format
            fvgrev=AlertTypeConfig(enabled=True),  # New
        )

        assert settings.rev.enabled is True
        assert settings.fvgrev.enabled is True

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
            fvgrev=AlertTypeConfig(enabled=False),
        )

        # Serialize to dict
        data = original.model_dump()

        # Deserialize back
        restored = AlertTypesSettings(**data)

        assert restored.rev.enabled == original.rev.enabled
        assert restored.fvgrev.enabled == original.fvgrev.enabled


class TestPowerAlertTypeDefaults:
    """PWR / PIN alert types from the power-move.pine integration.

    VREV and RCLM are intentionally NOT on the profile — they're TTS/visibility
    only (see TTS_ONLY_SOURCES). Tests here confirm the schema rejects them
    and that stored JSONB with vrev/rclm keys drops them silently.
    """

    def test_pwr_default_disabled(self):
        """PWR defaults disabled — opt-in trade-alert path."""
        s = AlertTypesSettings()
        assert s.pwr.enabled is False
        assert isinstance(s.pwr, AlertTypeConfig)

    def test_pin_default_disabled(self):
        """PIN defaults disabled — opt-in trade-alert path."""
        s = AlertTypesSettings()
        assert s.pin.enabled is False
        assert isinstance(s.pin, AlertTypeConfig)

    def test_pwr_only_profile_validates(self):
        """A profile with ONLY pwr enabled satisfies at_least_one_enabled."""
        s = AlertTypesSettings(
            rev={"enabled": False},
            pwr={"enabled": True},
        )
        assert s.pwr.enabled is True
        assert s.rev.enabled is False

    def test_pin_only_profile_validates(self):
        """A profile with ONLY pin enabled satisfies at_least_one_enabled."""
        s = AlertTypesSettings(
            rev={"enabled": False},
            pin={"enabled": True},
        )
        assert s.pin.enabled is True

    def test_vrev_key_silently_dropped(self):
        """vrev is not a configurable alert type. strip_removed_alert_types drops it
        so legacy JSONB loads cleanly, but the resulting model exposes no vrev field."""
        s = AlertTypesSettings.model_validate({"vrev": {"enabled": True}})
        assert not hasattr(s, "vrev")

    def test_rclm_key_silently_dropped(self):
        """rclm is not a configurable alert type. strip_removed_alert_types drops it
        so legacy JSONB loads cleanly, but the resulting model exposes no rclm field."""
        s = AlertTypesSettings.model_validate({"rclm": {"enabled": True}})
        assert not hasattr(s, "rclm")

    def test_stored_vrev_rclm_keys_silently_dropped(self):
        """Legacy JSONB with vrev/rclm keys loads cleanly (strip_removed_alert_types)."""
        raw = {
            "rev": {"enabled": True},
            "vrev": {"enabled": True},
            "rclm": {"enabled": False},
        }
        s = AlertTypesSettings.model_validate(raw)
        assert s.rev.enabled is True
        # vrev/rclm are stripped before validation; the resulting model has no such attrs
        assert not hasattr(s, "vrev")
        assert not hasattr(s, "rclm")

    def test_no_alert_types_enabled_raises(self):
        """All-disabled raises (validator enforces at-least-one-enabled)."""
        import pytest

        with pytest.raises(ValueError, match="At least one alert type"):
            AlertTypesSettings(
                rev={"enabled": False},
                pwr={"enabled": False},
                pin={"enabled": False},
            )

    def test_pwr_accepts_dict(self):
        """Dict format works (matches DB JSONB load path)."""
        s = AlertTypesSettings(rev=False, pwr={"enabled": True, "allowed_windows": []})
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

    def test_independent_of_rev_dc_exit(self):
        """power_dc_exit_enabled and rev_dc_exit_enabled are independent toggles."""
        from schemas.trading_profiles import FVGREVAlertTypeConfig

        cfg = FVGREVAlertTypeConfig(rev_dc_exit_enabled=False, power_dc_exit_enabled=True)
        assert cfg.rev_dc_exit_enabled is False
        assert cfg.power_dc_exit_enabled is True


class TestQualificationSettings:
    """Tests for QualificationSettings with alert_types."""

    def test_default_alert_types(self):
        """Qualification settings should have default alert types."""
        settings = QualificationSettings()

        assert settings.alert_types.rev.enabled is True
        assert settings.alert_types.fvgrev.enabled is False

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
                    "fvgrev": {"enabled": False},
                },
            },
            management={
                "max_open_contracts_rth": 3,
                "exit_settings": {
                    "stop_loss": {"initial": 10.0},  # Points against trade
                },
            },
        )

        assert settings.position.ticker == "MES"
        assert settings.qualification.alert_types.rev.enabled is True
        assert settings.qualification.alert_types.fvgrev.enabled is False

    def test_backward_compat_full_profile(self):
        """Profile with old boolean alert_types format should still work."""
        settings = ProfileSettings(
            position={"ticker": "MES", "quantity": 1},
            qualification={
                "alert_types": {
                    "rev": True,
                    "fvgrev": False,
                },
            },
            management={
                "max_open_contracts_rth": 3,
                "exit_settings": {
                    "stop_loss": {"initial": 10.0},  # Points against trade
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
                },
            },
            management={
                "max_open_contracts_rth": 3,
                "exit_settings": {
                    "stop_loss": {"initial": 10.0},
                },
            },
        )

        assert settings.qualification.alert_types.rev.enabled is True


class TestGateSettingsBackwardCompat:
    """Backward compatibility for gate key renames."""

    def test_old_conviction_fading_key_silently_dropped(self):
        """Old profiles with conviction_fading key should load without error.

        TradeGatesSettings has extra='ignore', so unknown keys are dropped.
        After the DB migration renames the key, this covers any edge case
        where an unmigrated profile is loaded.
        """
        gates = TradeGatesSettings.model_validate(
            {
                "conviction_fading": {"enabled": True},
                "opposing_conviction": {"enabled": False},
            }
        )
        # Old key silently ignored, new key used
        assert gates.opposing_conviction.enabled is False

    def test_opposing_conviction_gate_parses(self):
        """New opposing_conviction gate key parses correctly."""
        gates = TradeGatesSettings.model_validate({"opposing_conviction": {"enabled": True}})
        assert gates.opposing_conviction.enabled is True


class TestRemainderSettings:
    """Tests for RemainderSettings schema."""

    def test_remainder_quantity_none_means_all_remaining(self):
        """quantity=None should mean 'close all remaining contracts'."""
        r = RemainderSettings(enabled=True, points=100.0, quantity=None)
        assert r.quantity is None

    def test_remainder_quantity_exceeding_position_coerced_to_none(self):
        """remainder.quantity > position.quantity should be silently coerced to None.

        remainder.quantity is not exposed in the UI and the trade engine
        hardcodes quantity=0 (all remaining), so coerce rather than reject.
        """
        profile = ProfileSettings.model_validate(
            {
                "position": {"ticker": "MNQ", "quantity": 8},
                "qualification": {},
                "management": {
                    "max_open_contracts_rth": 10,
                    "exit_settings": {
                        "take_profit": {
                            "remainder": {
                                "enabled": True,
                                "points": 100.0,
                                "quantity": 9,
                            }
                        }
                    },
                },
            }
        )
        assert profile.management.exit_settings.take_profit.remainder.quantity is None
