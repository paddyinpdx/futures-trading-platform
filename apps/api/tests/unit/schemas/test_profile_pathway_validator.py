"""Unit tests for ProfileSettings pathway validators related to HTFMR.

Covers:
  - `ProfileSettings.at_least_one_pathway_enabled`: at least one of
    `qualification.alert_types.fvgrev.enabled` OR `htfmr.enabled` must be
    true; otherwise validation fails. Replaces an older
    `AlertTypesSettings.at_least_one_enabled` validator that only knew
    about fvgrev/bbrev — that one was decommissioned because HTFMR is a
    peer pathway outside `alert_types` and would have been invisible to a
    local check.
  - `AlertTypesSettings.strip_removed_alert_types`: silently drops legacy
    `bbrev` blocks from stored JSONB so old profiles still load now that
    BBREV has been removed as a trade-opening pathway.

These rules are enforced at multiple layers (Pydantic + router-side
`_validate_backtest_request`), so the schema-layer test guards the
deepest layer.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from schemas.trading_profiles import (
    AlertTypesSettings,
    ExitSettings,
    FVGREVAlertTypeConfig,
    HTFMRSettings,
    ManagementSettings,
    PositionSettings,
    ProfileSettings,
    QualificationSettings,
    StopLossSettings,
)


def _minimal_profile(
    *,
    fvgrev_enabled: bool,
    htfmr_enabled: bool,
) -> ProfileSettings:
    """Construct a minimally-valid ProfileSettings with the requested toggles."""
    return ProfileSettings(
        position=PositionSettings(ticker="MNQ", quantity=2),
        qualification=QualificationSettings(
            alert_types=AlertTypesSettings(
                fvgrev=FVGREVAlertTypeConfig(enabled=fvgrev_enabled),
            )
        ),
        management=ManagementSettings(
            exit_settings=ExitSettings(stop_loss=StopLossSettings(initial=50)),
            max_open_contracts_rth=2,
        ),
        htfmr=HTFMRSettings(enabled=htfmr_enabled),
    )


class TestAtLeastOnePathwayEnabled:
    """ProfileSettings.at_least_one_pathway_enabled validator."""

    def test_only_fvgrev_enabled_validates(self) -> None:
        """The legacy FVGREV-only profile shape must still validate."""
        ps = _minimal_profile(fvgrev_enabled=True, htfmr_enabled=False)
        assert ps.qualification.alert_types.fvgrev.enabled is True
        assert ps.htfmr.enabled is False

    def test_only_htfmr_enabled_validates(self) -> None:
        """A profile with FVGREV off but HTFMR on must validate — this is
        the configuration that broke before the validator was moved up to
        ProfileSettings (the old AlertTypesSettings-local check didn't
        know about HTFMR)."""
        ps = _minimal_profile(fvgrev_enabled=False, htfmr_enabled=True)
        assert ps.qualification.alert_types.fvgrev.enabled is False
        assert ps.htfmr.enabled is True

    def test_both_enabled_validates(self) -> None:
        """FVGREV and HTFMR can run in parallel — the validator should
        not require mutual exclusion."""
        ps = _minimal_profile(fvgrev_enabled=True, htfmr_enabled=True)
        assert ps.qualification.alert_types.fvgrev.enabled is True
        assert ps.htfmr.enabled is True

    def test_nothing_enabled_raises(self) -> None:
        """Profile with no trade-opening pathway must be rejected with
        the specific error message — the router validator key-matches
        the message text to produce the user-facing 422 detail."""
        with pytest.raises(ValidationError) as exc_info:
            _minimal_profile(fvgrev_enabled=False, htfmr_enabled=False)
        err_str = str(exc_info.value)
        assert "at least one trade-opening pathway" in err_str.lower()
        assert "fvgrev" in err_str.lower()
        assert "htfmr" in err_str.lower()

    def test_default_profile_validates_with_just_fvgrev(self) -> None:
        """The HTFMRSettings() default has enabled=False, so a profile
        that simply omits the htfmr block from JSONB still validates as
        long as FVGREV is enabled. Guards against accidentally requiring
        htfmr in the JSON payload."""
        # Same as above but build without explicitly setting htfmr — exercise
        # the default_factory path.
        ps = ProfileSettings(
            position=PositionSettings(ticker="MNQ", quantity=2),
            qualification=QualificationSettings(
                alert_types=AlertTypesSettings(
                    fvgrev=FVGREVAlertTypeConfig(enabled=True),
                )
            ),
            management=ManagementSettings(
                exit_settings=ExitSettings(stop_loss=StopLossSettings(initial=50)),
                max_open_contracts_rth=2,
            ),
            # htfmr omitted — Pydantic default_factory builds HTFMRSettings(enabled=False)
        )
        assert ps.htfmr.enabled is False  # default
        assert ps.qualification.alert_types.fvgrev.enabled is True


class TestStripRemovedAlertTypes:
    """AlertTypesSettings.strip_removed_alert_types silently drops legacy
    keys that are no longer fields on the schema. Without this, old JSONB
    profiles carrying e.g. a `bbrev` block would fail validation due to
    `extra="forbid"`.
    """

    def test_legacy_bbrev_block_is_dropped(self) -> None:
        """A profile JSONB shaped like the pre-removal default (with bbrev
        config) must load cleanly. This was the steady-state shape stored
        in trading_profiles.settings before BBREV was retired as a
        pathway — failing to strip would break every saved profile."""
        legacy_payload = {
            "fvgrev": {"enabled": True},
            "bbrev": {
                "source": "BBREV_CROSS",
                "enabled": False,
                "stop_initial": 30.0,
                "tp_points": None,
            },
        }
        at = AlertTypesSettings.model_validate(legacy_payload)
        assert at.fvgrev.enabled is True
        # bbrev is no longer a field — the dropped key shouldn't end up
        # anywhere in the validated model.
        assert "bbrev" not in at.model_dump()

    def test_preserves_fvgrev_when_stripping_bbrev(self) -> None:
        """The strip-pass operates on the input dict before field
        validation, so its presence MUST NOT affect surviving fields."""
        payload = {
            "fvgrev": {
                "enabled": True,
                "stale_trade_be": {
                    "enabled": True,
                    "minutes": 30,
                    "session": "rth",
                    "min_profit_points": 25.0,
                },
            },
            "bbrev": {"enabled": False},
        }
        at = AlertTypesSettings.model_validate(payload)
        assert at.fvgrev.enabled is True
        assert at.fvgrev.stale_trade_be is not None
        assert at.fvgrev.stale_trade_be.enabled is True
        assert at.fvgrev.stale_trade_be.minutes == 30
        assert at.fvgrev.stale_trade_be.session == "rth"
        assert at.fvgrev.stale_trade_be.min_profit_points == 25.0

    def test_unknown_keys_still_fail_when_not_in_strip_list(self) -> None:
        """Strip-list is intentional, not blanket. Unknown keys that
        aren't in the legacy strip list must still error out so we don't
        silently swallow typos like `fvgrec` (typo of fvgrev)."""
        with pytest.raises(ValidationError) as exc_info:
            AlertTypesSettings.model_validate(
                {"fvgrev": {"enabled": True}, "fvgrec": {"enabled": True}}
            )
        # extra="forbid" rejects unknown keys
        assert "fvgrec" in str(exc_info.value).lower() or "extra" in str(exc_info.value).lower()

    def test_strip_idempotent_when_legacy_key_absent(self) -> None:
        """A modern profile (no bbrev key at all) loads identically."""
        at = AlertTypesSettings.model_validate({"fvgrev": {"enabled": True}})
        assert at.fvgrev.enabled is True
