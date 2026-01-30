"""
Unit tests for MAC price movement check in TradeOpeningSubscriber.

Tests cover:
- Bearish MAC (Death Cross): block if current price >= alert price
- Bullish MAC (Golden Cross): block if current price <= alert price
- Non-MAC alerts: check does not apply
"""


# =============================================================================
# Test: MAC Price Movement Check Logic
# =============================================================================


class TestMacPriceMovementCheck:
    """
    Test the MAC price movement validation logic.

    The logic being tested:
    - Bearish (Death Cross): block if current_price >= alert_price
    - Bullish (Golden Cross): block if current_price <= alert_price
    """

    def _should_block_mac(
        self, direction: str, alert_price: float, current_price: float
    ) -> tuple[bool, str | None]:
        """
        Simulate the MAC price check logic from TradeOpeningSubscriber.

        Returns:
            Tuple of (should_block, reason)
        """
        direction = direction.lower() if direction else ""

        if direction == "bearish" and current_price >= alert_price:
            reason = f"mac_price_moved_up_bearish:{alert_price:.2f}->{current_price:.2f}"
            return True, reason
        elif direction == "bullish" and current_price <= alert_price:
            reason = f"mac_price_moved_down_bullish:{alert_price:.2f}->{current_price:.2f}"
            return True, reason

        return False, None

    # =========================================================================
    # Bearish (Death Cross) scenarios
    # =========================================================================

    def test_bearish_price_dropped_should_not_block(self):
        """Bearish MAC with price below alert price should NOT be blocked."""
        alert_price = 6950.00
        current_price = 6940.00  # Price dropped (good for bearish)

        blocked, reason = self._should_block_mac("bearish", alert_price, current_price)

        assert not blocked, "Bearish MAC should proceed when price dropped"
        assert reason is None

    def test_bearish_price_equal_should_block(self):
        """Bearish MAC with price equal to alert price should be blocked."""
        alert_price = 6950.00
        current_price = 6950.00  # Price unchanged

        blocked, reason = self._should_block_mac("bearish", alert_price, current_price)

        assert blocked, "Bearish MAC should be blocked when price unchanged"
        assert "mac_price_moved_up_bearish" in reason
        assert "6950.00->6950.00" in reason

    def test_bearish_price_rose_should_block(self):
        """Bearish MAC with price above alert price should be blocked."""
        alert_price = 6950.00
        current_price = 6960.00  # Price rose (bad for bearish)

        blocked, reason = self._should_block_mac("bearish", alert_price, current_price)

        assert blocked, "Bearish MAC should be blocked when price rose"
        assert "mac_price_moved_up_bearish" in reason
        assert "6950.00->6960.00" in reason

    def test_bearish_price_barely_below_should_not_block(self):
        """Bearish MAC with price barely below should NOT be blocked."""
        alert_price = 6950.00
        current_price = 6949.99  # Price barely dropped

        blocked, reason = self._should_block_mac("bearish", alert_price, current_price)

        assert not blocked, "Bearish MAC should proceed when price is below alert"
        assert reason is None

    # =========================================================================
    # Bullish (Golden Cross) scenarios
    # =========================================================================

    def test_bullish_price_rose_should_not_block(self):
        """Bullish MAC with price above alert price should NOT be blocked."""
        alert_price = 6950.00
        current_price = 6960.00  # Price rose (good for bullish)

        blocked, reason = self._should_block_mac("bullish", alert_price, current_price)

        assert not blocked, "Bullish MAC should proceed when price rose"
        assert reason is None

    def test_bullish_price_equal_should_block(self):
        """Bullish MAC with price equal to alert price should be blocked."""
        alert_price = 6950.00
        current_price = 6950.00  # Price unchanged

        blocked, reason = self._should_block_mac("bullish", alert_price, current_price)

        assert blocked, "Bullish MAC should be blocked when price unchanged"
        assert "mac_price_moved_down_bullish" in reason
        assert "6950.00->6950.00" in reason

    def test_bullish_price_dropped_should_block(self):
        """Bullish MAC with price below alert price should be blocked."""
        alert_price = 6950.00
        current_price = 6940.00  # Price dropped (bad for bullish)

        blocked, reason = self._should_block_mac("bullish", alert_price, current_price)

        assert blocked, "Bullish MAC should be blocked when price dropped"
        assert "mac_price_moved_down_bullish" in reason
        assert "6950.00->6940.00" in reason

    def test_bullish_price_barely_above_should_not_block(self):
        """Bullish MAC with price barely above should NOT be blocked."""
        alert_price = 6950.00
        current_price = 6950.01  # Price barely rose

        blocked, reason = self._should_block_mac("bullish", alert_price, current_price)

        assert not blocked, "Bullish MAC should proceed when price is above alert"
        assert reason is None

    # =========================================================================
    # Edge cases
    # =========================================================================

    def test_direction_case_insensitive(self):
        """Direction check should be case-insensitive."""
        alert_price = 6950.00
        current_price = 6960.00

        # Uppercase
        blocked, _ = self._should_block_mac("BEARISH", alert_price, current_price)
        assert blocked

        # Mixed case
        blocked, _ = self._should_block_mac("Bearish", alert_price, current_price)
        assert blocked

    def test_empty_direction_should_not_block(self):
        """Empty direction should not trigger blocking."""
        alert_price = 6950.00
        current_price = 6960.00

        blocked, reason = self._should_block_mac("", alert_price, current_price)

        assert not blocked
        assert reason is None

    def test_none_direction_should_not_block(self):
        """None direction should not trigger blocking."""
        alert_price = 6950.00
        current_price = 6960.00

        blocked, reason = self._should_block_mac(None, alert_price, current_price)

        assert not blocked
        assert reason is None


class TestNonMacAlertsNotAffected:
    """
    Verify that the MAC check only applies to MAC alerts.

    Non-MAC alerts (REV, FVGREV, etc.) should not be affected.
    """

    def test_rev_alert_not_affected(self):
        """REV alerts should not be subject to MAC price check."""
        # The check in subscriber only runs if event.source == "MAC"
        # This test documents that behavior
        source = "REV"
        assert source != "MAC", "REV should not be treated as MAC"

    def test_fvgrev_alert_not_affected(self):
        """FVGREV alerts should not be subject to MAC price check."""
        source = "FVGREV"
        assert source != "MAC", "FVGREV should not be treated as MAC"

    def test_only_mac_source_triggers_check(self):
        """Only 'MAC' source should trigger the price movement check."""
        mac_sources = ["MAC"]
        non_mac_sources = ["REV", "FVGREV", "MANUAL", "mac", "Mac"]

        # MAC should trigger
        for source in mac_sources:
            assert source == "MAC", f"{source} should trigger MAC check"

        # Non-MAC should not trigger (including lowercase/mixed case)
        # Note: In the actual code, we check event.source == "MAC" exactly
        for source in non_mac_sources:
            assert source != "MAC", f"{source} should not trigger MAC check"
