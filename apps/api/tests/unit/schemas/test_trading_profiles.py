"""
Unit tests for trading profile schemas.

Tests schema validation, backward compatibility, and type conversions.
"""

from schemas.trading_profiles import (
    AlertTypeConfig,
    AlertTypesSettings,
    QualificationSettings,
    ProfileSettings,
    TakeProfitSettings,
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
        """Default settings — fvgrev enabled. BBREV was removed as a
        pathway (it's now TTS-only); only fvgrev remains as a field on
        AlertTypesSettings."""
        settings = AlertTypesSettings()

        assert settings.fvgrev.enabled is True
        # bbrev is no longer a field — must not be accessible.
        assert not hasattr(settings, "bbrev")

    def test_backward_compat_boolean_true(self):
        """Should accept boolean True and convert to AlertTypeConfig."""
        settings = AlertTypesSettings(fvgrev=True)

        assert isinstance(settings.fvgrev, AlertTypeConfig)
        assert settings.fvgrev.enabled is True

    def test_backward_compat_legacy_bbrev_block_stripped(self):
        """Old JSONB profiles carrying a `bbrev` block must still load
        — the strip-pass silently drops the legacy key. Replaces the
        old `test_backward_compat_boolean_false` test which used
        `bbrev=True` to keep one pathway enabled while fvgrev was off
        (a shape that's no longer expressible now that bbrev is not a
        pathway)."""
        settings = AlertTypesSettings.model_validate(
            {
                "fvgrev": {"enabled": True},
                "bbrev": {"enabled": True, "source": "BBREV_CROSS"},
            }
        )

        assert settings.fvgrev.enabled is True
        assert "bbrev" not in settings.model_dump()
        assert not hasattr(settings, "bbrev")

    def test_dict_format_conversion(self):
        """Should accept dict format (from JSON parsing)."""
        settings = AlertTypesSettings(fvgrev={"enabled": True})

        assert settings.fvgrev.enabled is True

    def test_serialization_roundtrip(self):
        """Settings should serialize and deserialize correctly. Only
        fvgrev is a field now."""
        original = AlertTypesSettings(
            fvgrev={"enabled": True},
        )

        data = original.model_dump()
        restored = AlertTypesSettings(**data)

        assert restored.fvgrev.enabled == original.fvgrev.enabled
        assert "bbrev" not in data


class TestRemovedAlertTypeStripping:
    """Profile JSONB may carry keys for alert types that no longer exist
    on the schema (rev/mac/pin/vrev/rclm/pwr/uturn/etc). They must drop
    silently via strip_removed_alert_types so existing profiles still load.
    """

    def test_removed_alert_type_keys_silently_dropped(self):
        """Legacy JSONB with all removed keys (including pwr/uturn) loads cleanly."""
        raw = {
            "fvgrev": {"enabled": True},
            "rev": {"enabled": True},
            "mac": {"enabled": True},
            "pin": {"enabled": True},
            "vrev": {"enabled": True},
            "rclm": {"enabled": False},
            "pwr": {"enabled": True},
            "uturn": {"enabled": True},
        }
        s = AlertTypesSettings.model_validate(raw)
        assert s.fvgrev.enabled is True
        # all removed keys are stripped before validation; no such attrs
        assert not hasattr(s, "rev")
        assert not hasattr(s, "mac")
        assert not hasattr(s, "pin")
        assert not hasattr(s, "vrev")
        assert not hasattr(s, "rclm")
        assert not hasattr(s, "pwr")
        assert not hasattr(s, "uturn")

    def test_no_alert_types_enabled_validates_at_alert_types_layer(self):
        """Constructing AlertTypesSettings with `fvgrev` disabled is OK
        at this layer — the "at least one pathway" invariant now lives
        on `ProfileSettings.at_least_one_pathway_enabled` because HTFMR
        (a peer pathway outside alert_types) would have been invisible
        to a local check on AlertTypesSettings.

        See `tests/unit/schemas/test_profile_pathway_validator.py` for
        the moved invariant; this test is intentionally minimal —
        verifying that AlertTypesSettings alone no longer raises.
        """
        # No assertion failure expected — model constructs fine.
        settings = AlertTypesSettings(fvgrev={"enabled": False})
        assert settings.fvgrev.enabled is False


class TestFvgrevLegacyKeyStripping:
    """FVGREVAlertTypeConfig drops removed keys (rev_dc_exit_enabled,
    power_dc_exit_enabled) from stored JSONB so old profiles still load."""

    def test_legacy_rev_dc_exit_enabled_silently_dropped(self):
        from schemas.trading_profiles import FVGREVAlertTypeConfig

        cfg = FVGREVAlertTypeConfig.model_validate({"enabled": True, "rev_dc_exit_enabled": False})
        assert not hasattr(cfg, "rev_dc_exit_enabled")

    def test_legacy_power_dc_exit_enabled_silently_dropped(self):
        from schemas.trading_profiles import FVGREVAlertTypeConfig

        cfg = FVGREVAlertTypeConfig.model_validate({"enabled": True, "power_dc_exit_enabled": True})
        assert not hasattr(cfg, "power_dc_exit_enabled")


class TestManagementLegacyKeyStripping:
    """ManagementSettings has extra='forbid', so removed keys present in stored
    prod JSONB must be stripped in migrate_legacy_fields or the profile 422s on
    load/save. The direction-change globals were replaced by the per-source
    close-matrix (alert_types.<src>.closes_*)."""

    def test_legacy_close_opposite_dir_trades_before_opening_dropped(self):
        from schemas.trading_profiles import ManagementSettings

        mgmt = ManagementSettings.model_validate(
            {"max_open_contracts_rth": 2, "close_opposite_dir_trades_before_opening": True}
        )
        assert not hasattr(mgmt, "close_opposite_dir_trades_before_opening")

    def test_legacy_cross_family_close_dropped(self):
        from schemas.trading_profiles import ManagementSettings

        mgmt = ManagementSettings.model_validate(
            {"max_open_contracts_rth": 2, "cross_family_close": True}
        )
        assert not hasattr(mgmt, "cross_family_close")

    def test_old_shape_prod_profile_loads(self):
        """An existing prod profile (htfmr + management.exit_settings +
        close_opposite_dir_trades_before_opening) must coerce into the new shape
        without error — the exact payload that 422'd before the strip fix."""
        settings = ProfileSettings.model_validate(
            {
                "position": {"ticker": "MNQ", "quantity": 2},
                "htfmr": {"enabled": False, "sources": {"lrctag": {"enabled": True}}},
                "qualification": {"alert_types": {"fvgrev": {"enabled": True}}},
                "management": {
                    "max_open_contracts_rth": 2,
                    "exit_settings": {"stop_loss": {"initial": 130}},
                    "close_opposite_dir_trades_before_opening": True,
                },
            }
        )
        assert not hasattr(settings, "htfmr")
        assert not hasattr(settings.management, "exit_settings")
        assert not hasattr(settings.management, "close_opposite_dir_trades_before_opening")
        # FVGREV gets its own factory-default exits (no migration from the old
        # global exit_settings — greenfield re-save).
        assert settings.qualification.alert_types.fvgrev.exit_settings.stop_loss.initial == 50.0
        assert settings.qualification.alert_types.lrctag.closes_fvgrev is True


class TestQualificationSettings:
    """Tests for QualificationSettings with alert_types."""

    def test_default_alert_types(self):
        """Qualification settings should have default alert types. Only
        fvgrev remains after the BBREV-as-pathway removal."""
        settings = QualificationSettings()

        assert settings.alert_types.fvgrev.enabled is True
        # bbrev is no longer a field on alert_types.
        assert not hasattr(settings.alert_types, "bbrev")


class TestProfileSettingsIntegration:
    """Integration tests for full profile settings structure."""

    def test_full_profile_with_alert_types(self):
        """Full profile should support alert type configuration. Legacy
        `bbrev` blocks in stored JSONB are silently stripped — verifies
        that a legacy-shaped profile loads without errors."""
        settings = ProfileSettings(
            position={"ticker": "MES", "quantity": 2},
            qualification={
                "alert_types": {
                    "fvgrev": {"enabled": True},
                    "bbrev": {"enabled": False},  # legacy key — stripped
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
        assert not hasattr(settings.qualification.alert_types, "bbrev")

    def test_backward_compat_full_profile(self):
        """Profile with old boolean alert_types format should still work.
        Legacy `bbrev: False` is silently stripped."""
        settings = ProfileSettings(
            position={"ticker": "MES", "quantity": 1},
            qualification={
                "alert_types": {
                    "fvgrev": True,
                    "bbrev": False,  # legacy key — stripped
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
        assert not hasattr(settings.qualification.alert_types, "bbrev")


class TestTakeProfitStrip:
    """TakeProfitSettings now carries ONLY fixed_twotp. Old stored JSONB may
    still hold key_level/remainder/min_level_distance_points/fallback_pts;
    strip_removed_kl_fields drops them on load and forces fixed_twotp.enabled
    True so existing profiles keep working."""

    def test_old_shape_kl_remainder_keys_stripped_and_fixed_forced_on(self):
        tp = TakeProfitSettings.model_validate(
            {
                "min_level_distance_points": 20,
                "key_level": {"enabled": True, "max_targets": 2, "distribution": [50, 50]},
                "remainder": {"enabled": True, "points": 40},
                "fallback_pts": 100,
            }
        )

        assert not hasattr(tp, "key_level")
        assert not hasattr(tp, "remainder")
        assert not hasattr(tp, "min_level_distance_points")
        assert not hasattr(tp, "fallback_pts")
        assert tp.fixed_twotp.enabled is True

    def test_stored_fixed_twotp_disabled_is_forced_on(self):
        tp = TakeProfitSettings.model_validate({"fixed_twotp": {"enabled": False}})
        assert tp.fixed_twotp.enabled is True
