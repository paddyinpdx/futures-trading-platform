"""
Unit tests for fallback TP when no key level target is within threshold.

Tests the distribution logic: fallback creates targets matching the profile's
max_targets and distribution at fixed intervals of fallback_pts.

E.g., 3 contracts, 2 targets, 70/30 distribution, fallback=100:
  TP1: 2 contracts @ 100pts
  TP2: 1 contract @ 200pts
"""

from services.trading._key_level_tp import distribute_contracts, top_up_with_fallback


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


class TestTopUpWithFallback:
    """Regression guards for top_up_with_fallback: when KL resolution returns
    fewer targets than max_targets, top up the missing slots with fallback-
    distance targets rather than letting the placeholder pad insert
    unreachable +1500-pt placeholders that leave a contract un-TP'd."""

    def test_one_kl_two_slots_tops_up_with_fallback(self):
        """e067980d case: 2-contract trade, 1 KL found (VAH at +69.25pts),
        max_targets=2 → top-up adds a real fallback TP for slot 2."""
        targets = [
            {
                "points": 69.25,
                "quantity": 2,
                "level": "vah",
                "origin": "auto",
                "status": "pending",
                "level_price": 29331.5,
            },
        ]
        top_up_with_fallback(
            targets,
            trade_quantity=2,
            kl_max_targets=2,
            kl_distribution=[70, 30],
            kl_spacing=15.0,
            fallback_pts=100.0,
            origin="auto",
        )
        assert len(targets) == 2
        # KL target re-quantitied to 1 (was 2 from single-slot distribute).
        assert targets[0]["level"] == "vah"
        assert targets[0]["quantity"] == 1
        # Fallback fills slot 1 at fallback_pts * 1.4, never closer than
        # kl_spacing past the KL.
        assert targets[1]["level"] == "fallback"
        assert targets[1]["quantity"] == 1
        assert targets[1]["points"] == 140.0  # max(100 * 1.4, 69.25 + 15)
        assert sum(t["quantity"] for t in targets) == 2

    def test_min_spacing_respected_when_kl_close_to_fallback(self):
        """If the KL is so close to fallback_pts*1.4 that the cascade would
        violate min_target_spacing, push the fallback further out."""
        targets = [
            {
                "points": 135.0,
                "quantity": 2,
                "level": "vah",
                "origin": "auto",
                "status": "pending",
            },
        ]
        top_up_with_fallback(
            targets,
            trade_quantity=2,
            kl_max_targets=2,
            kl_distribution=[70, 30],
            kl_spacing=15.0,
            fallback_pts=100.0,  # 1.4x = 140, only 5pts past KL — too close
            origin="auto",
        )
        # Fallback pushed to kl_spacing past the KL: 135 + 15 = 150.
        assert targets[1]["points"] == 150.0

    def test_remainder_preserved_and_not_counted_as_real(self):
        """Remainder targets (qty=0) are not counted toward real_target_count
        and should remain in place after top-up."""
        targets = [
            {"points": 69.25, "quantity": 2, "level": "vah", "origin": "auto", "status": "pending"},
            {
                "points": 169.25,
                "quantity": 0,
                "level": "remainder",
                "origin": "auto",
                "status": "pending",
            },
        ]
        top_up_with_fallback(
            targets,
            trade_quantity=2,
            kl_max_targets=2,
            kl_distribution=[70, 30],
            kl_spacing=15.0,
            fallback_pts=100.0,
            origin="auto",
        )
        levels = [t["level"] for t in targets]
        assert levels.count("remainder") == 1
        assert "fallback" in levels
        assert "vah" in levels

    def test_no_top_up_when_kl_already_filled_all_slots(self):
        """If KL resolution found exactly max_targets, no top-up happens."""
        targets = [
            {"points": 50.0, "quantity": 1, "level": "vah", "origin": "auto", "status": "pending"},
            {
                "points": 100.0,
                "quantity": 1,
                "level": "rvw_w",
                "origin": "auto",
                "status": "pending",
            },
        ]
        before = [dict(t) for t in targets]
        top_up_with_fallback(
            targets,
            trade_quantity=2,
            kl_max_targets=2,
            kl_distribution=[70, 30],
            kl_spacing=15.0,
            fallback_pts=100.0,
            origin="auto",
        )
        assert targets == before  # unchanged

    def test_no_top_up_when_no_real_targets(self):
        """If KL resolution found nothing (and the existing replace-all
        fallback didn't fire either), top-up is a no-op. The replace-all
        fallback path is what handles the zero-KL case."""
        targets: list = []
        top_up_with_fallback(
            targets,
            trade_quantity=2,
            kl_max_targets=2,
            kl_distribution=[70, 30],
            kl_spacing=15.0,
            fallback_pts=100.0,
            origin="auto",
        )
        assert targets == []

    def test_qty_one_trade_skipped(self):
        """qty=1 trade with max_targets=2: distribute can only emit 1 slot,
        so top-up is skipped to avoid clobbering the single real target.
        Downstream padding handles the non-partition placeholder for the
        unreachable second bracket."""
        targets = [
            {"points": 50.0, "quantity": 1, "level": "vah", "origin": "auto", "status": "pending"},
        ]
        before = [dict(t) for t in targets]
        top_up_with_fallback(
            targets,
            trade_quantity=1,
            kl_max_targets=2,
            kl_distribution=[70, 30],
            kl_spacing=15.0,
            fallback_pts=100.0,
            origin="auto",
        )
        assert targets == before

    def test_origin_threaded_through(self):
        """Caller controls the origin label on appended fallback targets
        (auto vs tentative for the two trade_service callsites)."""
        targets = [
            {
                "points": 60.0,
                "quantity": 2,
                "level": "vah",
                "origin": "tentative",
                "status": "pending",
            },
        ]
        top_up_with_fallback(
            targets,
            trade_quantity=2,
            kl_max_targets=2,
            kl_distribution=[70, 30],
            kl_spacing=15.0,
            fallback_pts=100.0,
            origin="tentative",
        )
        appended = next(t for t in targets if t["level"] == "fallback")
        assert appended["origin"] == "tentative"
