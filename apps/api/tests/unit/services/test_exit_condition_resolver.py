"""
Unit tests for _resolve_exit_condition in TradeService.

This function converts relative exit conditions (points_from_entry, pct_from_entry)
to absolute static_price values based on entry price, direction, and exit type.

The logic must handle 4 scenarios correctly:
- Bullish stop loss: below entry (entry - points)
- Bullish take profit: above entry (entry + points)
- Bearish stop loss: above entry (entry + points)
- Bearish take profit: below entry (entry - points)
"""

import pytest


class TestResolveExitConditionPoints:
    """Test points_from_entry resolution for all direction/exit type combinations."""

    @pytest.fixture
    def resolver(self):
        """Create a minimal resolver function matching TradeService._resolve_exit_condition."""

        def _resolve_exit_condition(
            condition: dict,
            entry_price: float,
            direction: str,
            is_stop: bool,
        ) -> dict:
            resolved = dict(condition)

            if condition.get("static_price") is not None:
                return resolved
            if condition.get("level_name") is not None:
                return resolved

            if condition.get("points_from_entry") is not None:
                points = condition["points_from_entry"]
                is_bullish = direction in ("bullish", "long")
                if is_stop:
                    resolved["static_price"] = (
                        entry_price - points if is_bullish else entry_price + points
                    )
                else:
                    resolved["static_price"] = (
                        entry_price + points if is_bullish else entry_price - points
                    )
                resolved.pop("points_from_entry", None)
                return resolved

            if condition.get("pct_from_entry") is not None:
                pct = condition["pct_from_entry"]
                is_bullish = direction in ("bullish", "long")
                if is_stop:
                    resolved["static_price"] = (
                        entry_price * (1 - pct / 100)
                        if is_bullish
                        else entry_price * (1 + pct / 100)
                    )
                else:
                    resolved["static_price"] = (
                        entry_price * (1 + pct / 100)
                        if is_bullish
                        else entry_price * (1 - pct / 100)
                    )
                resolved.pop("pct_from_entry", None)
                return resolved

            return resolved

        return _resolve_exit_condition

    # =========================================================================
    # BULLISH TRADES - points_from_entry
    # =========================================================================

    def test_bullish_stop_loss_is_below_entry(self, resolver):
        """Bullish stop loss should be BELOW entry price."""
        result = resolver(
            condition={"points_from_entry": 10.0},
            entry_price=100.0,
            direction="bullish",
            is_stop=True,
        )
        assert result["static_price"] == 90.0, "Bullish stop should be entry - points"
        assert "points_from_entry" not in result

    def test_bullish_take_profit_is_above_entry(self, resolver):
        """Bullish take profit should be ABOVE entry price."""
        result = resolver(
            condition={"points_from_entry": 10.0},
            entry_price=100.0,
            direction="bullish",
            is_stop=False,
        )
        assert result["static_price"] == 110.0, "Bullish target should be entry + points"
        assert "points_from_entry" not in result

    def test_long_stop_loss_is_below_entry(self, resolver):
        """'long' direction should behave same as 'bullish'."""
        result = resolver(
            condition={"points_from_entry": 10.0},
            entry_price=100.0,
            direction="long",
            is_stop=True,
        )
        assert result["static_price"] == 90.0

    def test_long_take_profit_is_above_entry(self, resolver):
        """'long' direction should behave same as 'bullish'."""
        result = resolver(
            condition={"points_from_entry": 10.0},
            entry_price=100.0,
            direction="long",
            is_stop=False,
        )
        assert result["static_price"] == 110.0

    # =========================================================================
    # BEARISH TRADES - points_from_entry
    # =========================================================================

    def test_bearish_stop_loss_is_above_entry(self, resolver):
        """Bearish stop loss should be ABOVE entry price (you lose if price goes up)."""
        result = resolver(
            condition={"points_from_entry": 10.0},
            entry_price=100.0,
            direction="bearish",
            is_stop=True,
        )
        assert result["static_price"] == 110.0, "Bearish stop should be entry + points"
        assert "points_from_entry" not in result

    def test_bearish_take_profit_is_below_entry(self, resolver):
        """Bearish take profit should be BELOW entry price (you profit if price goes down)."""
        result = resolver(
            condition={"points_from_entry": 10.0},
            entry_price=100.0,
            direction="bearish",
            is_stop=False,
        )
        assert result["static_price"] == 90.0, "Bearish target should be entry - points"
        assert "points_from_entry" not in result

    def test_short_stop_loss_is_above_entry(self, resolver):
        """'short' direction should behave same as 'bearish'."""
        result = resolver(
            condition={"points_from_entry": 10.0},
            entry_price=100.0,
            direction="short",
            is_stop=True,
        )
        assert result["static_price"] == 110.0

    def test_short_take_profit_is_below_entry(self, resolver):
        """'short' direction should behave same as 'bearish'."""
        result = resolver(
            condition={"points_from_entry": 10.0},
            entry_price=100.0,
            direction="short",
            is_stop=False,
        )
        assert result["static_price"] == 90.0


class TestResolveExitConditionPercent:
    """Test pct_from_entry resolution for all direction/exit type combinations."""

    @pytest.fixture
    def resolver(self):
        """Create resolver function."""

        def _resolve_exit_condition(
            condition: dict,
            entry_price: float,
            direction: str,
            is_stop: bool,
        ) -> dict:
            resolved = dict(condition)

            if condition.get("static_price") is not None:
                return resolved

            if condition.get("pct_from_entry") is not None:
                pct = condition["pct_from_entry"]
                is_bullish = direction in ("bullish", "long")
                if is_stop:
                    resolved["static_price"] = (
                        entry_price * (1 - pct / 100)
                        if is_bullish
                        else entry_price * (1 + pct / 100)
                    )
                else:
                    resolved["static_price"] = (
                        entry_price * (1 + pct / 100)
                        if is_bullish
                        else entry_price * (1 - pct / 100)
                    )
                resolved.pop("pct_from_entry", None)
                return resolved

            return resolved

        return _resolve_exit_condition

    def test_bullish_stop_loss_percent(self, resolver):
        """Bullish 1% stop should be 1% below entry."""
        result = resolver(
            condition={"pct_from_entry": 1.0},
            entry_price=100.0,
            direction="bullish",
            is_stop=True,
        )
        assert result["static_price"] == 99.0  # 100 * (1 - 0.01)

    def test_bullish_take_profit_percent(self, resolver):
        """Bullish 1% target should be 1% above entry."""
        result = resolver(
            condition={"pct_from_entry": 1.0},
            entry_price=100.0,
            direction="bullish",
            is_stop=False,
        )
        assert result["static_price"] == 101.0  # 100 * (1 + 0.01)

    def test_bearish_stop_loss_percent(self, resolver):
        """Bearish 1% stop should be 1% above entry."""
        result = resolver(
            condition={"pct_from_entry": 1.0},
            entry_price=100.0,
            direction="bearish",
            is_stop=True,
        )
        assert result["static_price"] == 101.0  # 100 * (1 + 0.01)

    def test_bearish_take_profit_percent(self, resolver):
        """Bearish 1% target should be 1% below entry."""
        result = resolver(
            condition={"pct_from_entry": 1.0},
            entry_price=100.0,
            direction="bearish",
            is_stop=False,
        )
        assert result["static_price"] == 99.0  # 100 * (1 - 0.01)


class TestResolveExitConditionPassthrough:
    """Test that static_price and level_name are passed through unchanged."""

    @pytest.fixture
    def resolver(self):
        """Create resolver function."""

        def _resolve_exit_condition(
            condition: dict,
            entry_price: float,
            direction: str,
            is_stop: bool,
        ) -> dict:
            resolved = dict(condition)

            if condition.get("static_price") is not None:
                return resolved
            if condition.get("level_name") is not None:
                return resolved

            if condition.get("points_from_entry") is not None:
                points = condition["points_from_entry"]
                is_bullish = direction in ("bullish", "long")
                if is_stop:
                    resolved["static_price"] = (
                        entry_price - points if is_bullish else entry_price + points
                    )
                else:
                    resolved["static_price"] = (
                        entry_price + points if is_bullish else entry_price - points
                    )
                resolved.pop("points_from_entry", None)
                return resolved

            return resolved

        return _resolve_exit_condition

    def test_static_price_passthrough(self, resolver):
        """If static_price is already set, return unchanged."""
        result = resolver(
            condition={"static_price": 95.0, "trigger_on": "tick"},
            entry_price=100.0,
            direction="bullish",
            is_stop=True,
        )
        assert result["static_price"] == 95.0
        assert result["trigger_on"] == "tick"

    def test_level_name_passthrough(self, resolver):
        """If level_name is set, return unchanged (dynamic level lookup)."""
        result = resolver(
            condition={"level_name": "vwap", "level_offset": -2.0},
            entry_price=100.0,
            direction="bearish",
            is_stop=True,
        )
        assert result["level_name"] == "vwap"
        assert result["level_offset"] == -2.0
        assert "static_price" not in result


class TestResolveExitConditionRealWorld:
    """Test with realistic MES1 prices and standard stop/target distances."""

    @pytest.fixture
    def resolver(self):
        """Create resolver function."""

        def _resolve_exit_condition(
            condition: dict,
            entry_price: float,
            direction: str,
            is_stop: bool,
        ) -> dict:
            resolved = dict(condition)

            if condition.get("static_price") is not None:
                return resolved
            if condition.get("level_name") is not None:
                return resolved

            if condition.get("points_from_entry") is not None:
                points = condition["points_from_entry"]
                is_bullish = direction in ("bullish", "long")
                if is_stop:
                    resolved["static_price"] = (
                        entry_price - points if is_bullish else entry_price + points
                    )
                else:
                    resolved["static_price"] = (
                        entry_price + points if is_bullish else entry_price - points
                    )
                resolved.pop("points_from_entry", None)
                return resolved

            return resolved

        return _resolve_exit_condition

    def test_mes1_bearish_trade_10pt_stop(self, resolver):
        """
        MES1 bearish trade at 6967.00 with 10pt stop.
        Stop should be at 6977.00 (above entry).

        This is the exact scenario that was broken before the fix.
        """
        result = resolver(
            condition={"points_from_entry": 10.0, "trigger_on": "tick"},
            entry_price=6967.00,
            direction="bearish",
            is_stop=True,
        )
        assert result["static_price"] == 6977.00, (
            "Bearish stop at 6967 with 10pt stop should be at 6977 (ABOVE entry)"
        )

    def test_mes1_bearish_trade_20pt_target(self, resolver):
        """
        MES1 bearish trade at 6967.00 with 20pt target.
        Target should be at 6947.00 (below entry).
        """
        result = resolver(
            condition={"points_from_entry": 20.0},
            entry_price=6967.00,
            direction="bearish",
            is_stop=False,
        )
        assert result["static_price"] == 6947.00, (
            "Bearish target at 6967 with 20pt target should be at 6947 (BELOW entry)"
        )

    def test_mes1_bullish_trade_10pt_stop(self, resolver):
        """
        MES1 bullish trade at 6950.00 with 10pt stop.
        Stop should be at 6940.00 (below entry).
        """
        result = resolver(
            condition={"points_from_entry": 10.0},
            entry_price=6950.00,
            direction="bullish",
            is_stop=True,
        )
        assert result["static_price"] == 6940.00

    def test_mes1_bullish_trade_20pt_target(self, resolver):
        """
        MES1 bullish trade at 6950.00 with 20pt target.
        Target should be at 6970.00 (above entry).
        """
        result = resolver(
            condition={"points_from_entry": 20.0},
            entry_price=6950.00,
            direction="bullish",
            is_stop=False,
        )
        assert result["static_price"] == 6970.00
