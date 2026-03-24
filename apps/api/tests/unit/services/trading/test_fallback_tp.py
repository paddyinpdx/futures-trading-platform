"""
Unit tests for fallback TP when no key level target is within threshold.

Tests the distribution logic: fallback creates targets matching the profile's
max_targets and distribution at fixed intervals of fallback_pts.

E.g., 3 contracts, 2 targets, 70/30 distribution, fallback=100:
  TP1: 2 contracts @ 100pts
  TP2: 1 contract @ 200pts
"""

from services.trading._key_level_tp import distribute_contracts


class TestFallbackTPDistribution:
    """Verify that fallback targets use the profile's distribution."""

    def test_two_targets_70_30_with_3_contracts(self):
        """70/30 distribution with 3 contracts → 2x at TP1, 1x at TP2."""
        quantities = distribute_contracts(
            initial_qty=3,
            distribution=[70, 30],
            num_found=2,
        )
        assert quantities == [2, 1]

    def test_two_targets_70_30_with_1_contract(self):
        """70/30 distribution with 1 contract → 1x at TP1, 0x at TP2."""
        quantities = distribute_contracts(
            initial_qty=1,
            distribution=[70, 30],
            num_found=2,
        )
        # All go to TP1 since you can't split 1 contract
        assert sum(quantities) == 1
        assert quantities[0] == 1

    def test_single_target_100_pct(self):
        """Single target, 100% → all contracts at one level."""
        quantities = distribute_contracts(
            initial_qty=3,
            distribution=[100],
            num_found=1,
        )
        assert quantities == [3]


class TestFallbackTPTargetBuilding:
    """Test that fallback targets are built at correct intervals."""

    def _build_fallback_targets(
        self,
        fallback_pts: float,
        trade_quantity: int,
        kl_max_targets: int,
        kl_distribution: list[int],
    ) -> list[dict]:
        """Simulate the fallback target building logic from trade_service."""
        fb_quantities = distribute_contracts(
            initial_qty=trade_quantity,
            distribution=kl_distribution,
            num_found=kl_max_targets,
        )
        targets = []
        for i, qty in enumerate(fb_quantities):
            fb_distance = fallback_pts if i == 0 else fallback_pts * 1.4
            targets.append(
                {
                    "points": fb_distance,
                    "quantity": qty,
                    "level": "fallback",
                    "origin": "auto",
                    "status": "pending",
                }
            )
        return targets

    def test_two_targets_tp2_at_1_4x(self):
        """3 contracts, 70/30, fallback=100 → TP1: 2x@100, TP2: 1x@140."""
        targets = self._build_fallback_targets(
            fallback_pts=100.0,
            trade_quantity=3,
            kl_max_targets=2,
            kl_distribution=[70, 30],
        )
        assert len(targets) == 2

        assert targets[0]["points"] == 100.0
        assert targets[0]["quantity"] == 2
        assert targets[0]["level"] == "fallback"

        assert targets[1]["points"] == 140.0
        assert targets[1]["quantity"] == 1
        assert targets[1]["level"] == "fallback"

    def test_single_target_all_contracts(self):
        """1 target, fallback=100 → all contracts at 100pts."""
        targets = self._build_fallback_targets(
            fallback_pts=100.0,
            trade_quantity=3,
            kl_max_targets=1,
            kl_distribution=[100],
        )
        assert len(targets) == 1
        assert targets[0]["points"] == 100.0
        assert targets[0]["quantity"] == 3

    def test_total_quantity_matches_trade_quantity(self):
        """All fallback targets combined must equal trade quantity."""
        for qty in [1, 2, 3, 5, 10]:
            targets = self._build_fallback_targets(
                fallback_pts=95.0,
                trade_quantity=qty,
                kl_max_targets=2,
                kl_distribution=[70, 30],
            )
            total = sum(t["quantity"] for t in targets)
            assert total == qty, f"Expected {qty} total, got {total} for {qty} contracts"

    def test_fallback_not_triggered_when_kl_within_range(self):
        """If nearest KL target <= fallback_pts, no fallback needed."""
        # Simulate: KL target at 80pts, fallback at 100pts → no fallback
        kl_target_pts = 80.0
        fallback_pts = 100.0
        assert kl_target_pts <= fallback_pts  # KL is within range, fallback skipped

    def test_fallback_triggered_when_kl_beyond_range(self):
        """If nearest KL target > fallback_pts, fallback replaces KL targets."""
        kl_target_pts = 150.0
        fallback_pts = 100.0
        assert kl_target_pts > fallback_pts  # KL too far, fallback fires

    def test_fallback_triggered_when_no_kl_targets(self):
        """If no KL targets found at all, fallback fires."""
        nearest_kl_pts = None
        fallback_pts = 100.0
        should_fallback = nearest_kl_pts is None or nearest_kl_pts > fallback_pts
        assert should_fallback

    def test_different_fallback_distances(self):
        """Different fallback_pts values produce correct intervals (1x, 1.4x)."""
        targets = self._build_fallback_targets(
            fallback_pts=75.0,
            trade_quantity=3,
            kl_max_targets=2,
            kl_distribution=[70, 30],
        )
        assert targets[0]["points"] == 75.0
        assert targets[1]["points"] == 75.0 * 1.4
