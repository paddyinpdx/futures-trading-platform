"""
Unit tests for the unified take-profit target collection.

Tests _take_profit_targets.collect_targets() which reads from the flat
targets[] list in exit_settings and returns pending NormalizedTarget items.

Pure unit tests — no DB needed.
"""

from services.trading._take_profit_targets import collect_targets


# =============================================================================
# collect_targets — basic extraction from flat targets[]
# =============================================================================


class TestCollectTargetsBasic:
    """Basic extraction from the flat targets[] list."""

    def test_extracts_single_pending_target(self):
        exit_settings = {
            "targets": [
                {
                    "points": 38.0,
                    "quantity": 3,
                    "level": "D21EMA",
                    "origin": "auto",
                    "status": "pending",
                },
            ]
        }
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert len(targets) == 1
        t = targets[0]
        assert t.points == 38.0
        assert t.quantity == 3
        assert t.exit_reason == "tp:D21EMA"
        assert t.level == "D21EMA"

    def test_extracts_multiple_targets_in_order(self):
        exit_settings = {
            "targets": [
                {
                    "points": 20.0,
                    "quantity": 3,
                    "level": "POC",
                    "origin": "auto",
                    "status": "pending",
                },
                {
                    "points": 60.0,
                    "quantity": 3,
                    "level": "custom",
                    "origin": "manual",
                    "status": "pending",
                },
                {
                    "points": 100.0,
                    "quantity": 0,
                    "level": "remainder",
                    "origin": "auto",
                    "status": "pending",
                },
            ]
        }
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert len(targets) == 3
        assert targets[0].exit_reason == "tp:POC"
        assert targets[1].exit_reason == "tp:custom"
        assert targets[2].exit_reason == "tp:remainder"

    def test_empty_targets_list_returns_empty(self):
        exit_settings = {"targets": []}
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert targets == []

    def test_no_targets_key_returns_empty(self):
        exit_settings = {"stop_loss": {"initial": 50.0}}
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert targets == []

    def test_empty_exit_settings_returns_empty(self):
        targets = collect_targets({}, initial_qty=12, remaining_qty=12)
        assert targets == []


# =============================================================================
# collect_targets — status-based filtering
# =============================================================================


class TestCollectTargetsStatusFiltering:
    """Targets with status 'filled' are skipped."""

    def test_skips_filled_targets(self):
        exit_settings = {
            "targets": [
                {
                    "points": 20.0,
                    "quantity": 3,
                    "level": "POC",
                    "origin": "auto",
                    "status": "filled",
                },
                {
                    "points": 60.0,
                    "quantity": 3,
                    "level": "custom",
                    "origin": "manual",
                    "status": "pending",
                },
            ]
        }
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert len(targets) == 1
        assert targets[0].level == "custom"

    def test_all_filled_returns_empty(self):
        exit_settings = {
            "targets": [
                {
                    "points": 20.0,
                    "quantity": 3,
                    "level": "POC",
                    "origin": "auto",
                    "status": "filled",
                },
                {
                    "points": 60.0,
                    "quantity": 3,
                    "level": "custom",
                    "origin": "manual",
                    "status": "filled",
                },
            ]
        }
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert targets == []

    def test_mixed_filled_and_pending(self):
        exit_settings = {
            "targets": [
                {"points": 20.0, "quantity": 3, "level": "POC", "status": "filled"},
                {"points": 40.0, "quantity": 3, "level": "custom", "status": "pending"},
                {"points": 60.0, "quantity": 6, "level": "D21EMA", "status": "filled"},
                {"points": 100.0, "quantity": 0, "level": "remainder", "status": "pending"},
            ]
        }
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=6)
        assert len(targets) == 2
        assert targets[0].level == "custom"
        assert targets[1].level == "remainder"


# =============================================================================
# collect_targets — remainder (quantity: 0)
# =============================================================================


class TestCollectTargetsRemainder:
    """Remainder targets (quantity=0) use remaining_qty as effective quantity."""

    def test_remainder_gets_remaining_qty(self):
        exit_settings = {
            "targets": [
                {
                    "points": 100.0,
                    "quantity": 0,
                    "level": "remainder",
                    "origin": "auto",
                    "status": "pending",
                },
            ]
        }
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=9)
        assert len(targets) == 1
        assert targets[0].quantity == 9
        assert targets[0].exit_reason == "tp:remainder"

    def test_remainder_with_full_remaining(self):
        exit_settings = {
            "targets": [
                {
                    "points": 80.0,
                    "quantity": 0,
                    "level": "remainder",
                    "origin": "auto",
                    "status": "pending",
                },
            ]
        }
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert targets[0].quantity == 12


# =============================================================================
# collect_targets — exit_reason format
# =============================================================================


class TestCollectTargetsExitReasons:
    """Exit reason is always tp:{level}."""

    def test_auto_level_exit_reason(self):
        exit_settings = {
            "targets": [
                {"points": 30.0, "quantity": 3, "level": "rvw_w", "status": "pending"},
            ]
        }
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert targets[0].exit_reason == "tp:rvw_w"

    def test_custom_exit_reason(self):
        exit_settings = {
            "targets": [
                {"points": 30.0, "quantity": 3, "level": "custom", "status": "pending"},
            ]
        }
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert targets[0].exit_reason == "tp:custom"

    def test_remainder_exit_reason(self):
        exit_settings = {
            "targets": [
                {"points": 100.0, "quantity": 0, "level": "remainder", "status": "pending"},
            ]
        }
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert targets[0].exit_reason == "tp:remainder"

    def test_fvg_level_exit_reason(self):
        exit_settings = {
            "targets": [
                {"points": 20.0, "quantity": 3, "level": "fvg_bull", "status": "pending"},
            ]
        }
        targets = collect_targets(exit_settings, initial_qty=6, remaining_qty=6)
        assert targets[0].exit_reason == "tp:fvg_bull"

    def test_defaults_level_to_custom(self):
        """Target without level field defaults to 'custom'."""
        exit_settings = {
            "targets": [
                {"points": 30.0, "quantity": 3, "status": "pending"},
            ]
        }
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert targets[0].exit_reason == "tp:custom"
        assert targets[0].level == "custom"


# =============================================================================
# collect_targets — edge cases
# =============================================================================


class TestCollectTargetsEdgeCases:
    """Edge cases and invalid data handling."""

    def test_targets_not_a_list(self):
        exit_settings = {"targets": "invalid"}
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert targets == []

    def test_target_not_a_dict(self):
        exit_settings = {"targets": ["not_a_dict", 42]}
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert targets == []

    def test_target_missing_points(self):
        exit_settings = {"targets": [{"quantity": 3, "level": "custom", "status": "pending"}]}
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert targets == []

    def test_target_non_numeric_points(self):
        exit_settings = {"targets": [{"points": "bad", "quantity": 3, "status": "pending"}]}
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert targets == []

    def test_target_defaults_quantity_to_zero(self):
        """Missing quantity defaults to 0 (= all remaining)."""
        exit_settings = {"targets": [{"points": 30.0, "level": "custom", "status": "pending"}]}
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert targets[0].quantity == 12  # 0 → remaining_qty

    def test_target_without_status_treated_as_pending(self):
        """Target without explicit status is not skipped (only 'filled' is skipped)."""
        exit_settings = {"targets": [{"points": 30.0, "quantity": 3, "level": "custom"}]}
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert len(targets) == 1

    def test_skips_invalid_keeps_valid(self):
        """Invalid targets are skipped, valid ones returned."""
        exit_settings = {
            "targets": [
                {"quantity": 3},  # Missing points
                "not_a_dict",
                {"points": "bad", "quantity": 3, "status": "pending"},
                {"points": 50.0, "quantity": 3, "level": "custom", "status": "pending"},
            ]
        }
        targets = collect_targets(exit_settings, initial_qty=12, remaining_qty=12)
        assert len(targets) == 1
        assert targets[0].points == 50.0
