"""Unit tests for placeholder TP padding.

Covers every case in the §Qty split (Option B) table from
plans/oca-native-brackets.md.
"""

import pytest

from domain.types import TargetDict
from services.trading._placeholder_tp import (
    PLACEHOLDER_LEVEL,
    PLACEHOLDER_ORIGIN,
    PLACEHOLDER_TP_POINTS,
    enforce_bracket_invariant,
    is_placeholder_target,
    pad_targets_with_placeholders,
)


def _real(points: float, qty: int, level: str = "rvw_w") -> TargetDict:
    return {
        "points": points,
        "quantity": qty,
        "level": level,
        "origin": "auto",
        "status": "pending",
    }


def _manual(points: float, qty: int) -> TargetDict:
    return {
        "points": points,
        "quantity": qty,
        "level": "custom",
        "origin": "manual",
        "status": "pending",
    }


def _remainder() -> TargetDict:
    return {
        "points": 80.0,
        "quantity": 0,
        "level": "remainder",
        "origin": "auto",
        "status": "pending",
    }


class TestPadTwoReal:
    """2 real targets pass through when sum(qty) == position_qty."""

    def test_two_real_sum_matches(self):
        out = pad_targets_with_placeholders([_real(30.0, 1), _real(60.0, 1)], 2)
        assert len(out) == 2
        assert [t["quantity"] for t in out] == [1, 1]
        assert [t["points"] for t in out] == [30.0, 60.0]
        assert [t["origin"] for t in out] == ["auto", "auto"]

    def test_two_real_sorted_by_points(self):
        out = pad_targets_with_placeholders([_real(60.0, 1), _real(30.0, 1)], 2)
        assert [t["points"] for t in out] == [30.0, 60.0]

    def test_two_real_qty_sum_matches_preserves_user_split(self):
        # A configured split that already partitions position_qty is kept as-is.
        out = pad_targets_with_placeholders([_real(30.0, 1), _real(60.0, 2)], 3)
        assert [t["points"] for t in out] == [30.0, 60.0]
        assert [t["quantity"] for t in out] == [1, 2]

    def test_two_real_qty_under_position_auto_distributes(self):
        # THE qty>2 BUG: a 3-contract trade with the default 2-TP config (1+1=2)
        # under-covers. Must distribute 3 across the two existing legs (nearer
        # leg gets the ceil) → 2 + 1, with NO naked/uncovered contract.
        out = pad_targets_with_placeholders([_real(30.0, 1), _real(60.0, 1)], 3)
        assert [t["points"] for t in out] == [30.0, 60.0]
        assert [t["quantity"] for t in out] == [2, 1]
        assert sum(int(t["quantity"]) for t in out) == 3

    def test_two_real_qty4_distributes_two_two(self):
        out = pad_targets_with_placeholders([_real(30.0, 1), _real(60.0, 1)], 4)
        assert [t["quantity"] for t in out] == [2, 2]

    def test_two_real_qty_over_position_auto_distributes(self):
        # Over-provisioned (sum 3 > position 2) caps to a 2-contract partition.
        out = pad_targets_with_placeholders([_real(30.0, 1), _real(60.0, 2)], 2)
        assert [t["quantity"] for t in out] == [1, 1]
        assert sum(int(t["quantity"]) for t in out) == 2

    def test_two_real_with_remainder_dropped(self):
        # The qty=0 'remainder' sentinel is vestigial in the native-bracket model
        # (no IBKR order, no consumer) — pad drops it so it never reaches
        # exit_settings or the trade card. Regression for 83839a2a.
        out = pad_targets_with_placeholders([_real(30.0, 1), _real(60.0, 1), _remainder()], 2)
        assert len(out) == 2
        assert all(t["level"] != "remainder" for t in out)


class TestPadOneReal:
    """1 real target: placeholder fills slot 2."""

    def test_one_real_partial_qty_placeholder_takes_remainder(self):
        out = pad_targets_with_placeholders([_real(30.0, 1)], 2)
        assert len(out) == 2
        real_slot = out[0]
        ph_slot = out[1]
        assert real_slot["origin"] == "auto"
        assert real_slot["quantity"] == 1
        assert real_slot["points"] == 30.0
        assert ph_slot["origin"] == PLACEHOLDER_ORIGIN
        assert ph_slot["quantity"] == 1
        assert ph_slot["points"] == PLACEHOLDER_TP_POINTS[1]

    def test_one_real_full_qty_on_multi_contract_shaves_to_runner(self):
        # pos=2, user's single TP wants full qty 2 → shave real to qty=1,
        # placeholder qty=1 (partition, both real bracket children at IBKR).
        # When real TP fills, OCA REDUCE_WITH_BLOCK cancels the placeholder
        # and resizes the stop, leaving the second contract protected only
        # by the resized stop — the "runner."
        out = pad_targets_with_placeholders([_real(30.0, 2)], 2)
        assert len(out) == 2
        assert out[0]["quantity"] == 1
        assert out[0]["points"] == 30.0
        assert out[0]["origin"] == "auto"
        assert out[1]["quantity"] == 1
        assert out[1]["origin"] == PLACEHOLDER_ORIGIN
        assert out[1]["points"] == PLACEHOLDER_TP_POINTS[1]

    def test_one_real_over_qty_clamped_via_runner_shave(self):
        # Defensive: caller passes qty > position. Same shave path collapses
        # the over-qty into position_qty - 1; placeholder takes the remaining 1.
        out = pad_targets_with_placeholders([_real(30.0, 5)], 2)
        assert out[0]["quantity"] == 1
        assert out[1]["origin"] == PLACEHOLDER_ORIGIN
        assert out[1]["quantity"] == 1

    def test_one_real_on_single_contract_single_bracket(self):
        # pos=1: a 1-lot is a single native bracket → exactly ONE qty>0 TP.
        # The user's real target is kept; no placeholder is added.
        out = pad_targets_with_placeholders([_real(30.0, 1)], 1)
        assert len(out) == 1
        assert out[0]["quantity"] == 1
        assert out[0]["points"] == 30.0
        assert out[0]["origin"] == "auto"

    def test_two_real_on_single_contract_keeps_nearest(self):
        # pos=1 with two reals → keep the nearest (smallest points), drop the far.
        out = pad_targets_with_placeholders([_real(60.0, 1), _real(30.0, 1)], 1)
        assert len(out) == 1
        assert out[0]["points"] == 30.0
        assert out[0]["quantity"] == 1

    def test_one_real_large_position_placeholder_takes_residual(self):
        # pos=3, real qty=1 → placeholder qty=2
        out = pad_targets_with_placeholders([_real(30.0, 1)], 3)
        assert len(out) == 2
        assert out[0]["quantity"] == 1
        assert out[1]["quantity"] == 2
        assert out[1]["origin"] == PLACEHOLDER_ORIGIN

    def test_one_manual_target_preserved(self):
        out = pad_targets_with_placeholders([_manual(30.0, 1)], 2)
        assert out[0]["origin"] == "manual"
        assert out[0]["level"] == "custom"
        assert out[1]["origin"] == PLACEHOLDER_ORIGIN


class TestPadZeroReal:
    """No real targets: two placeholders."""

    def test_zero_real_two_contract_splits_one_one(self):
        out = pad_targets_with_placeholders([], 2)
        assert len(out) == 2
        assert [t["points"] for t in out] == list(PLACEHOLDER_TP_POINTS)
        assert [t["quantity"] for t in out] == [1, 1]
        assert all(t["origin"] == PLACEHOLDER_ORIGIN for t in out)

    def test_zero_real_single_contract_single_placeholder(self):
        out = pad_targets_with_placeholders([], 1)
        assert len(out) == 1
        assert out[0]["quantity"] == 1
        assert out[0]["origin"] == PLACEHOLDER_ORIGIN
        assert out[0]["points"] == PLACEHOLDER_TP_POINTS[0]

    def test_zero_real_three_contract_ceil_floor(self):
        # pos=3 → (2, 1)
        out = pad_targets_with_placeholders([], 3)
        assert [t["quantity"] for t in out] == [2, 1]

    def test_zero_real_four_contract_two_two(self):
        out = pad_targets_with_placeholders([], 4)
        assert [t["quantity"] for t in out] == [2, 2]


class TestInvariants:
    """Structural invariants the helper enforces."""

    def test_more_than_two_real_raises(self):
        with pytest.raises(ValueError, match="At most 2"):
            pad_targets_with_placeholders([_real(20.0, 1), _real(40.0, 1), _real(60.0, 1)], 3)

    def test_remainder_target_not_counted_as_real(self):
        # 2 real + 1 remainder is fine (remainder passes through)
        out = pad_targets_with_placeholders([_real(30.0, 1), _real(60.0, 1), _remainder()], 2)
        assert sum(1 for t in out if t["level"] != "remainder") == 2

    def test_invalid_position_qty_zero_raises(self):
        with pytest.raises(ValueError, match="position_qty"):
            pad_targets_with_placeholders([], 0)

    def test_output_contains_exactly_two_qty_gt_zero_targets(self):
        cases = [
            ([], 2),
            ([_real(30.0, 1)], 2),
            ([_real(30.0, 1), _real(60.0, 1)], 2),
            ([_real(30.0, 1), _remainder()], 2),
            ([], 5),
        ]
        for targets, pos in cases:
            out = pad_targets_with_placeholders(targets, pos)
            real_count = sum(
                1 for t in out if t.get("quantity", 0) > 0 and t.get("level") != "remainder"
            )
            assert real_count == 2, f"failed for targets={targets}, pos={pos}"

    def test_output_real_targets_are_not_mutated_input(self):
        original = _real(30.0, 2)
        snapshot = dict(original)
        pad_targets_with_placeholders([original], 2)
        assert original == snapshot, "helper mutated input target"

    def test_pad_is_idempotent(self):
        # Re-padding pad()'s own output must be a no-op — otherwise a
        # limit-price edit re-pads the stored targets and corrupts them.
        # Regression: qty=1 [q1,q1] -> [q1,q0] via the 2-real auto-distribute
        # branch, which then tripped the placement invariant (2026-06-22
        # trade 734d9ad1, qty=1 MNQ short edit -> HTTP 500).
        cases = [
            ([], 1),
            ([_real(30.0, 1)], 1),
            ([_real(60.0, 1), _real(30.0, 1)], 1),
            ([], 2),
            ([_real(30.0, 1)], 2),
            ([_real(30.0, 1), _real(60.0, 1)], 2),
            ([], 3),
        ]
        for targets, pos in cases:
            once = pad_targets_with_placeholders(targets, pos)
            twice = pad_targets_with_placeholders(once, pos)
            assert twice == once, f"pad not idempotent for targets={targets}, pos={pos}"

    def test_single_contract_yields_one_qty_gt_zero_target(self):
        for targets in ([], [_real(30.0, 1)], [_real(30.0, 1), _remainder()]):
            out = pad_targets_with_placeholders(targets, 1)
            real_count = sum(
                1 for t in out if t.get("quantity", 0) > 0 and t.get("level") != "remainder"
            )
            assert real_count == 1, f"failed for targets={targets}"


class TestEnforceBracketInvariant:
    """enforce_bracket_invariant validates a complete exit_settings payload."""

    def _settings(self, stop_price=19990.0, targets=None):
        s: dict = {"stop_loss": {"price": stop_price}}
        if targets is not None:
            s["targets"] = targets
        return s

    def test_valid_settings_with_two_real_targets_pass_through(self):
        settings = self._settings(targets=[_real(30.0, 1), _real(60.0, 1)])
        result = enforce_bracket_invariant(settings, position_qty=2)
        assert len(result["targets"]) == 2
        assert result["targets"][0]["origin"] == "auto"
        assert result["stop_loss"]["price"] == 19990.0

    def test_valid_settings_with_one_real_target_padded(self):
        settings = self._settings(targets=[_real(30.0, 1)])
        result = enforce_bracket_invariant(settings, position_qty=2)
        assert len(result["targets"]) == 2
        placeholder = result["targets"][1]
        assert placeholder["origin"] == PLACEHOLDER_ORIGIN
        assert placeholder["points"] == PLACEHOLDER_TP_POINTS[1]

    def test_valid_settings_with_no_targets_padded_to_two(self):
        settings = self._settings(targets=[])
        result = enforce_bracket_invariant(settings, position_qty=2)
        assert len(result["targets"]) == 2
        assert all(t["origin"] == PLACEHOLDER_ORIGIN for t in result["targets"])

    def test_missing_stop_loss_raises(self):
        settings = {"targets": [_real(30.0, 1), _real(60.0, 1)]}
        with pytest.raises(ValueError, match="stop_loss.price"):
            enforce_bracket_invariant(settings, position_qty=2)

    def test_stop_loss_without_price_raises(self):
        settings = {"stop_loss": {"initial": 10.0}, "targets": []}
        with pytest.raises(ValueError, match="stop_loss.price"):
            enforce_bracket_invariant(settings, position_qty=2)

    def test_stop_loss_with_zero_price_raises(self):
        settings = self._settings(stop_price=0.0, targets=[])
        with pytest.raises(ValueError, match="stop_loss.price"):
            enforce_bracket_invariant(settings, position_qty=2)

    def test_more_than_two_real_targets_raises(self):
        settings = self._settings(targets=[_real(20.0, 1), _real(40.0, 1), _real(60.0, 1)])
        with pytest.raises(ValueError, match="At most 2"):
            enforce_bracket_invariant(settings, position_qty=3)

    def test_invalid_target_type_raises(self):
        settings = {"stop_loss": {"price": 19990.0}, "targets": "not a list"}
        with pytest.raises(ValueError, match="targets must be a list"):
            enforce_bracket_invariant(settings, position_qty=2)


class TestPlaceholderHelpers:
    def test_is_placeholder_true(self):
        out = pad_targets_with_placeholders([], 2)
        for t in out:
            assert is_placeholder_target(t) is True

    def test_is_placeholder_false_for_real(self):
        assert is_placeholder_target(_real(30.0, 1)) is False
        assert is_placeholder_target(_manual(30.0, 1)) is False
        assert is_placeholder_target(_remainder()) is False

    def test_placeholder_constants_are_strictly_increasing(self):
        assert PLACEHOLDER_TP_POINTS[0] < PLACEHOLDER_TP_POINTS[1]

    def test_placeholder_level_and_origin_match_constants(self):
        out = pad_targets_with_placeholders([], 2)
        assert out[0]["level"] == PLACEHOLDER_LEVEL
        assert out[0]["origin"] == PLACEHOLDER_ORIGIN
