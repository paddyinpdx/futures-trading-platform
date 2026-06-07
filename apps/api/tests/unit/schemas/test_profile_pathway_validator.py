"""Unit tests for ProfileSettings pathway validators + legacy JSONB stripping.

Covers:
  - `ProfileSettings.at_least_one_pathway_enabled`: at least one of the
    trade-opening sources
    (`qualification.alert_types.{fvgrev,fvgcbo,lrctag,htfpvtswp}`) must be
    enabled; otherwise validation fails.
  - `AlertTypesSettings.strip_removed_alert_types` + `ProfileSettings`/`FVGREV`
    strip-passes: silently drop legacy keys (`bbrev`, top-level `htfmr`,
    `fvgrev.stale_trade_be` — now under `exit_settings.time_based`) so old
    JSONB profiles still load under `extra="forbid"`.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from schemas.trading_profiles import (
    AlertTypesSettings,
    ExitSettings,
    ManagementSettings,
    PositionSettings,
    ProfileSettings,
    QualificationSettings,
    StopLossSettings,
)


def _minimal_profile(*, fvgrev_enabled: bool, lrctag_enabled: bool) -> ProfileSettings:
    """Construct a minimally-valid ProfileSettings with the requested toggles."""
    return ProfileSettings(
        position=PositionSettings(ticker="MNQ", quantity=2),
        qualification=QualificationSettings(
            alert_types=AlertTypesSettings.model_validate(
                {
                    "fvgrev": {
                        "enabled": fvgrev_enabled,
                        "exit_settings": ExitSettings(
                            stop_loss=StopLossSettings(initial=50)
                        ).model_dump(),
                    },
                    "lrctag": {"enabled": lrctag_enabled},
                }
            )
        ),
        management=ManagementSettings(max_open_contracts_rth=2),
    )


class TestAtLeastOnePathwayEnabled:
    def test_only_fvgrev_enabled_validates(self) -> None:
        ps = _minimal_profile(fvgrev_enabled=True, lrctag_enabled=False)
        assert ps.qualification.alert_types.fvgrev.enabled is True
        assert ps.qualification.alert_types.lrctag.enabled is False

    def test_only_lrctag_enabled_validates(self) -> None:
        ps = _minimal_profile(fvgrev_enabled=False, lrctag_enabled=True)
        assert ps.qualification.alert_types.fvgrev.enabled is False
        assert ps.qualification.alert_types.lrctag.enabled is True

    def test_both_enabled_validates(self) -> None:
        ps = _minimal_profile(fvgrev_enabled=True, lrctag_enabled=True)
        assert ps.qualification.alert_types.fvgrev.enabled is True
        assert ps.qualification.alert_types.lrctag.enabled is True

    def test_nothing_enabled_raises(self) -> None:
        with pytest.raises(ValidationError) as exc_info:
            _minimal_profile(fvgrev_enabled=False, lrctag_enabled=False)
        err = str(exc_info.value).lower()
        assert "at least one trade-opening source" in err
        assert "fvgrev" in err

    def test_htfpvtswp_only_validates(self) -> None:
        ps = ProfileSettings(
            position=PositionSettings(ticker="MNQ", quantity=2),
            qualification=QualificationSettings(
                alert_types=AlertTypesSettings.model_validate({"htfpvtswp": {"enabled": True}})
            ),
            management=ManagementSettings(max_open_contracts_rth=2),
        )
        assert ps.qualification.alert_types.htfpvtswp.enabled is True
        assert ps.qualification.alert_types.fvgrev.enabled is True  # default on

    def test_fvgcbo_defaults_disabled(self) -> None:
        at = AlertTypesSettings()
        assert at.fvgcbo.enabled is False
        # FVGCBO owns its exit_settings (peer of FVGREV); no close-row flags.
        assert at.fvgcbo.exit_settings is not None

    def test_fvgcbo_only_pathway_validates(self) -> None:
        """FVGCBO alone (FVGREV explicitly off) satisfies the pathway invariant."""
        ps = ProfileSettings(
            position=PositionSettings(ticker="MNQ", quantity=2),
            qualification=QualificationSettings(
                alert_types=AlertTypesSettings.model_validate(
                    {"fvgrev": {"enabled": False}, "fvgcbo": {"enabled": True}}
                )
            ),
            management=ManagementSettings(max_open_contracts_rth=2),
        )
        assert ps.qualification.alert_types.fvgcbo.enabled is True
        assert ps.qualification.alert_types.fvgrev.enabled is False


class TestExitSettingsForSource:
    """The single per-source exit_settings resolver used by both the trade
    service and the alert subscriber (replaces a duplicated if/elif chain)."""

    def test_each_source_returns_its_own_exit_settings(self) -> None:
        at = AlertTypesSettings()
        assert at.exit_settings_for_source("FVGREV") is at.fvgrev.exit_settings
        assert at.exit_settings_for_source("FVGCBO") is at.fvgcbo.exit_settings
        assert at.exit_settings_for_source("LRCTAG") is at.lrctag.exit_settings
        assert at.exit_settings_for_source("HTFPVTSWP") is at.htfpvtswp.exit_settings

    def test_case_insensitive(self) -> None:
        at = AlertTypesSettings()
        assert at.exit_settings_for_source("fvgcbo") is at.fvgcbo.exit_settings

    def test_unknown_or_none_returns_none(self) -> None:
        at = AlertTypesSettings()
        assert at.exit_settings_for_source("MANUAL") is None
        assert at.exit_settings_for_source(None) is None


class TestStripLegacyKeys:
    def test_legacy_bbrev_block_is_dropped(self) -> None:
        at = AlertTypesSettings.model_validate(
            {"fvgrev": {"enabled": True}, "bbrev": {"enabled": False, "source": "BBREV_CROSS"}}
        )
        assert at.fvgrev.enabled is True
        assert "bbrev" not in at.model_dump()

    def test_legacy_fvgrev_stale_trade_be_key_is_dropped(self) -> None:
        """`stale_trade_be` moved into `exit_settings.time_based`; the old
        top-level key on the fvgrev config must be stripped, not error."""
        at = AlertTypesSettings.model_validate(
            {"fvgrev": {"enabled": True, "stale_trade_be": {"enabled": True, "minutes": 30}}}
        )
        assert at.fvgrev.enabled is True
        assert "stale_trade_be" not in at.fvgrev.model_dump()

    def test_legacy_top_level_htfmr_block_is_dropped(self) -> None:
        ps = ProfileSettings.model_validate(
            {
                "position": {"ticker": "MNQ", "quantity": 2},
                "qualification": {"alert_types": {"fvgrev": {"enabled": True}}},
                "management": {"max_open_contracts_rth": 2},
                "htfmr": {"enabled": True, "sources": {}},
            }
        )
        assert "htfmr" not in ps.model_dump()

    def test_unknown_keys_still_fail(self) -> None:
        with pytest.raises(ValidationError):
            AlertTypesSettings.model_validate(
                {"fvgrev": {"enabled": True}, "fvgrec": {"enabled": True}}
            )
