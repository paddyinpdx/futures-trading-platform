"""
Unit tests for the unified take-profit target collection.

Tests _take_profit_targets.collect_targets() which normalizes all TP sources
(key level, remainder, manual scale-out) into a single priority-ordered list.

Pure unit tests — no DB needed.
"""

from services.trading._take_profit_targets import (
    _strip_fvg_price_suffix,
    collect_targets,
)


# =============================================================================
# collect_targets — basic extraction
# =============================================================================


class TestCollectTargetsKeyLevel:
    """Key Level TP extraction (priority 1)."""

    def test_extracts_key_level_target(self):
        exit_settings = {
            "take_profit": {
                "key_level": {
                    "target_points": 38.0,
                    "quantity": 3,
                    "level_name": "D21EMA",
                    "target_price": 6038.0,
                }
            }
        }
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert len(targets) == 1
        t = targets[0]
        assert t.source == "key_level"
        assert t.points == 38.0
        assert t.quantity == 3
        assert t.exit_reason == "key_level_tp:D21EMA"
        assert t.level_name == "D21EMA"
        assert t.filled == 0  # initial_qty == remaining_qty → 0 filled

    def test_key_level_filled_from_quantity_delta(self):
        """KL TP infers filled from initial_qty - remaining_qty."""
        exit_settings = {
            "take_profit": {
                "key_level": {
                    "target_points": 38.0,
                    "quantity": 3,
                    "level_name": "POC",
                }
            }
        }
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=9)
        assert targets[0].filled == 3  # 12 - 9 = 3

    def test_key_level_skipped_when_no_target_points(self):
        exit_settings = {"take_profit": {"key_level": {"quantity": 3, "level_name": "POC"}}}
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert len(targets) == 0

    def test_fvg_level_name_stripped(self):
        exit_settings = {
            "take_profit": {
                "key_level": {
                    "target_points": 20.0,
                    "quantity": 3,
                    "level_name": "fvg_bull_25000.50",
                }
            }
        }
        targets = collect_targets(exit_settings, initial_qty=6, remaining_qty=6)
        assert targets[0].exit_reason == "key_level_tp:fvg_bull"


class TestCollectTargetsRemainder:
    """Remainder TP extraction (priority 2)."""

    def test_extracts_remainder_target(self):
        exit_settings = {"take_profit": {"remainder": {"enabled": True, "points": 60.0}}}
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert len(targets) == 1
        t = targets[0]
        assert t.source == "remainder"
        assert t.points == 60.0
        assert t.quantity == 0  # 0 = all remaining
        assert t.exit_reason == "remainder_tp"

    def test_remainder_with_explicit_quantity(self):
        exit_settings = {
            "take_profit": {"remainder": {"enabled": True, "points": 60.0, "quantity": 6}}
        }
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert targets[0].quantity == 6

    def test_remainder_skipped_when_disabled(self):
        exit_settings = {"take_profit": {"remainder": {"enabled": False, "points": 60.0}}}
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert len(targets) == 0

    def test_remainder_skipped_when_not_present(self):
        exit_settings = {"take_profit": {}}
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert len(targets) == 0


class TestCollectTargetsManualScaleOut:
    """Manual scale-out targets extraction (priority 3)."""

    def test_extracts_manual_targets(self):
        exit_settings = {
            "scale_out": {
                "enabled": True,
                "targets": [
                    {"points": 62.0, "quantity": 3, "manual": True},
                    {"points": 405.0, "quantity": 6, "manual": True},
                ],
            }
        }
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert len(targets) == 2
        assert targets[0].points == 62.0
        assert targets[0].quantity == 3
        assert targets[0].source == "manual"
        assert targets[0].exit_reason == "scale_out_tp"
        assert targets[1].points == 405.0
        assert targets[1].quantity == 6

    def test_manual_target_with_filled(self):
        """Targets with filled > 0 are partially consumed."""
        exit_settings = {
            "scale_out": {
                "enabled": True,
                "targets": [
                    {"points": 62.0, "quantity": 6, "manual": True, "filled": 3},
                ],
            }
        }
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=9)
        assert targets[0].filled == 3

    def test_manual_target_defaults_filled_to_zero(self):
        exit_settings = {
            "scale_out": {
                "enabled": True,
                "targets": [{"points": 62.0, "quantity": 3}],
            }
        }
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert targets[0].filled == 0

    def test_skips_invalid_targets(self):
        exit_settings = {
            "scale_out": {
                "enabled": True,
                "targets": [
                    {"quantity": 3},  # Missing points
                    "not_a_dict",
                    {"points": "bad", "quantity": 3},  # Non-numeric points
                    {"points": 50.0, "quantity": 3},  # Valid
                ],
            }
        }
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert len(targets) == 1
        assert targets[0].points == 50.0


# =============================================================================
# collect_targets — priority ordering
# =============================================================================


class TestCollectTargetsPriority:
    """All three sources collected in correct priority order."""

    def test_all_three_sources_in_priority_order(self):
        exit_settings = {
            "take_profit": {
                "key_level": {
                    "target_points": 20.0,
                    "quantity": 3,
                    "level_name": "POC",
                },
                "remainder": {"enabled": True, "points": 100.0},
            },
            "scale_out": {
                "enabled": True,
                "targets": [{"points": 60.0, "quantity": 3, "manual": True}],
            },
        }
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert len(targets) == 3
        assert targets[0].source == "key_level"
        assert targets[1].source == "remainder"
        assert targets[2].source == "manual"

    def test_empty_exit_settings(self):
        targets = collect_targets({}, initial_qty=12, remaining_qty=12)
        assert targets == []

    def test_no_take_profit_key(self):
        exit_settings = {"stop_loss": {"initial": 50.0}}
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert targets == []

    def test_only_manual_targets(self):
        exit_settings = {
            "scale_out": {
                "enabled": True,
                "targets": [{"points": 62.0, "quantity": 3}],
            }
        }
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert len(targets) == 1
        assert targets[0].source == "manual"


# =============================================================================
# _strip_fvg_price_suffix
# =============================================================================


class TestStripFvgPriceSuffix:
    def test_strips_price_from_fvg_name(self):
        assert _strip_fvg_price_suffix("fvg_bull_25000.50") == "fvg_bull"

    def test_leaves_non_fvg_names_alone(self):
        assert _strip_fvg_price_suffix("D21EMA") == "D21EMA"
        assert _strip_fvg_price_suffix("POC") == "POC"

    def test_leaves_fvg_without_price_suffix(self):
        assert _strip_fvg_price_suffix("fvg_bull") == "fvg_bull"

    def test_leaves_fvg_with_non_numeric_suffix(self):
        assert _strip_fvg_price_suffix("fvg_bull_zone") == "fvg_bull_zone"


# =============================================================================
# Edge cases
# =============================================================================


class TestCollectTargetsEdgeCases:
    """Edge cases and boundary conditions."""

    def test_take_profit_not_a_dict(self):
        """take_profit value is not a dict — should be handled gracefully."""
        exit_settings = {"take_profit": "invalid"}
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert targets == []

    def test_scale_out_not_a_dict(self):
        exit_settings = {"scale_out": "invalid"}
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert targets == []

    def test_scale_out_targets_not_a_list(self):
        exit_settings = {"scale_out": {"enabled": True, "targets": "invalid"}}
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert targets == []

    def test_key_level_defaults_quantity_to_1(self):
        exit_settings = {"take_profit": {"key_level": {"target_points": 20.0, "level_name": "POC"}}}
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert targets[0].quantity == 1

    def test_remainder_defaults_points_to_40(self):
        """Remainder with missing points defaults to 40."""
        exit_settings = {"take_profit": {"remainder": {"enabled": True}}}
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert targets[0].points == 40.0

    def test_remainder_with_non_numeric_points_defaults(self):
        exit_settings = {"take_profit": {"remainder": {"enabled": True, "points": "bad"}}}
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert targets[0].points == 40.0

    def test_manual_target_defaults_quantity_to_1(self):
        exit_settings = {
            "scale_out": {
                "enabled": True,
                "targets": [{"points": 30.0}],
            }
        }
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert targets[0].quantity == 1

    def test_filled_exceeds_quantity_treated_as_fully_consumed(self):
        """If filled >= quantity in the monitoring loop, unfilled <= 0 → skip.

        collect_targets just reports the values; the monitoring loop skips via
        unfilled <= 0 check. Verify the data is faithfully passed through.
        """
        exit_settings = {
            "scale_out": {
                "enabled": True,
                "targets": [{"points": 30.0, "quantity": 3, "filled": 5}],
            }
        }
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert targets[0].filled == 5
        assert targets[0].quantity == 3
        # unfilled = 3 - 5 = -2, monitoring loop will skip
