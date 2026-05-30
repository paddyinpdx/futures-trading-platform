"""
Tests for fixed two-target take-profit resolution.

When `take_profit.fixed_twotp.enabled` is true, two TP targets are placed at
fixed point distances from entry (entry ± tp1_pts / tp2_pts) with explicit
per-leg quantities. Mutually exclusive with key_level scanning.
"""

import pytest
from pydantic import ValidationError

from schemas.trading_profiles import (
    FixedTwoTpSettings,
    KeyLevelSettings,
    TakeProfitSettings,
)
from services.trading._fixed_twotp import (
    build_fixed_twotp_targets,
    get_fixed_twotp_cfg,
)


class TestFixedTwoTpTargets:
    def test_long_targets_at_tp1_tp2_above_entry(self):
        cfg = {"enabled": True, "tp1_pts": 75.0, "tp1_qty": 1, "tp2_pts": 125.0, "tp2_qty": 1}
        targets = build_fixed_twotp_targets(cfg, entry_price=29900.0, direction="bullish")

        assert len(targets) == 2
        assert targets[0]["level_price"] == pytest.approx(29975.0)
        assert targets[0]["points"] == pytest.approx(75.0)
        assert targets[0]["quantity"] == 1
        assert targets[0]["level"] == "fixed_tp1"
        assert targets[0]["origin"] == "auto"
        assert targets[0]["status"] == "pending"

        assert targets[1]["level_price"] == pytest.approx(30025.0)
        assert targets[1]["points"] == pytest.approx(125.0)
        assert targets[1]["quantity"] == 1
        assert targets[1]["level"] == "fixed_tp2"

    def test_short_targets_below_entry(self):
        cfg = {"enabled": True, "tp1_pts": 75.0, "tp1_qty": 1, "tp2_pts": 125.0, "tp2_qty": 1}
        targets = build_fixed_twotp_targets(cfg, entry_price=29900.0, direction="bearish")

        assert targets[0]["level_price"] == pytest.approx(29825.0)
        assert targets[1]["level_price"] == pytest.approx(29775.0)

    def test_per_leg_quantity(self):
        cfg = {"enabled": True, "tp1_pts": 75.0, "tp1_qty": 2, "tp2_pts": 125.0, "tp2_qty": 1}
        targets = build_fixed_twotp_targets(cfg, entry_price=29900.0, direction="bullish")
        assert targets[0]["quantity"] == 2
        assert targets[1]["quantity"] == 1

    def test_long_alias_direction_matches_bullish(self):
        cfg = {"enabled": True, "tp1_pts": 50.0, "tp1_qty": 1, "tp2_pts": 100.0, "tp2_qty": 1}
        targets_long = build_fixed_twotp_targets(cfg, entry_price=100.0, direction="long")
        targets_bullish = build_fixed_twotp_targets(cfg, entry_price=100.0, direction="bullish")
        assert targets_long[0]["level_price"] == targets_bullish[0]["level_price"]


class TestGetFixedTwotpCfg:
    def test_returns_cfg_when_enabled(self):
        tp = {"fixed_twotp": {"enabled": True, "tp1_pts": 75.0}}
        cfg = get_fixed_twotp_cfg(tp)
        assert cfg is not None
        assert cfg["tp1_pts"] == 75.0

    def test_returns_none_when_disabled(self):
        tp = {"fixed_twotp": {"enabled": False, "tp1_pts": 75.0}}
        assert get_fixed_twotp_cfg(tp) is None

    def test_returns_none_when_absent(self):
        tp = {"key_level": {"enabled": True}}
        assert get_fixed_twotp_cfg(tp) is None

    def test_returns_none_when_take_profit_not_dict(self):
        assert get_fixed_twotp_cfg(None) is None
        assert get_fixed_twotp_cfg("not a dict") is None


class TestFixedTwotpSchemaValidation:
    def test_rejects_both_kl_and_fixed_enabled(self):
        with pytest.raises(
            ValidationError, match="key_level and fixed_twotp cannot both be enabled"
        ):
            TakeProfitSettings(
                key_level=KeyLevelSettings(enabled=True),
                fixed_twotp=FixedTwoTpSettings(enabled=True),
            )

    def test_allows_only_fixed_enabled(self):
        tp = TakeProfitSettings(
            key_level=KeyLevelSettings(enabled=False),
            fixed_twotp=FixedTwoTpSettings(enabled=True),
        )
        assert tp.fixed_twotp is not None and tp.fixed_twotp.enabled is True

    def test_allows_only_kl_enabled(self):
        tp = TakeProfitSettings(
            key_level=KeyLevelSettings(enabled=True),
            fixed_twotp=FixedTwoTpSettings(enabled=False),
        )
        assert tp.key_level is not None and tp.key_level.enabled is True

    def test_defaults_are_safe(self):
        ftp = FixedTwoTpSettings()
        assert ftp.enabled is False
        assert ftp.tp1_pts == 100.0
        assert ftp.tp1_qty == 1
        assert ftp.tp2_pts == 100.0
        assert ftp.tp2_qty == 1
