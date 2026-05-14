"""Tests for DynamicLevelSubscriber → BracketController integration.

When a dynamic level (rvw_d, 2dvw, etc.) updates and an open trade has TPs
or stop anchored to that level, the subscriber should:
1. Update the in-DB targets/stop_loss to reflect the new level price
2. Trigger ONE bracket.request_modify per trade (not per-leg) so the OCA
   group is rebuilt atomically — never multiple modify_limit_order calls
   that previously hit Error 10326 on OCA siblings.
"""

from __future__ import annotations

import json
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest

from events import LevelUpdatedEvent
from subscribers.dynamic_level_subscriber import DynamicLevelSubscriber


@pytest.fixture
def make_trade():
    """Build a trade dict with TP/stop anchored to a named level."""

    def _make(
        *,
        trade_id: UUID | None = None,
        ticker: str = "MES",
        direction: str = "long",
        entry_price: float = 6050.0,
        tp_level: str = "rvw_d",
        tp_level_price: float = 6060.0,
        stop_level: str | None = None,
        stop_level_price: float | None = None,
        ibkr_entry_order_id: str | None = "100",
    ):
        targets = [
            {
                "level": tp_level,
                "points": tp_level_price - entry_price
                if direction == "long"
                else entry_price - tp_level_price,
                "level_price": tp_level_price,
                "quantity": 1,
                "status": "pending",
            },
            {
                "level": "tp2",
                "points": 25.0,
                "level_price": 6075.0,
                "quantity": 1,
                "status": "pending",
            },
        ]
        stop_loss: dict[str, float | str] = {"price": 6040.0}
        if stop_level is not None:
            stop_loss["level"] = stop_level
            if stop_level_price is not None:
                stop_loss["price"] = stop_level_price

        return {
            "id": trade_id or uuid4(),
            "ticker": ticker,
            "direction": direction,
            "entry_price": Decimal(str(entry_price)),
            "exit_settings": json.dumps({"stop_loss": stop_loss, "targets": targets}),
            "ibkr_entry_order_id": ibkr_entry_order_id,
        }

    return _make


@pytest.fixture
def make_engine():
    """Build a fake TradeService with mock repo and bracket controller."""

    def _make(open_trades):
        engine = MagicMock()
        engine.get_open_trades = AsyncMock(return_value=open_trades)
        engine.trade_repo = AsyncMock()
        engine.trade_repo.update_trade_targets = AsyncMock()
        engine.trade_repo.update_trade_stop_price = AsyncMock()
        engine.trade_repo.get_trade_by_id = AsyncMock(return_value=open_trades[0])
        engine.bracket = MagicMock()
        engine.bracket.request_modify = AsyncMock(return_value=True)
        return engine

    return _make


# =============================================================================
# Tests
# =============================================================================


class TestDynamicLevelToBracket:
    """Verify subscriber routes level updates through BracketController.request_modify."""

    @pytest.mark.asyncio
    async def test_tp_level_change_triggers_single_modify_with_tp_prices(
        self, make_trade, make_engine
    ):
        """A TP-anchored level change → request_modify with new_tp_prices set."""
        trade = make_trade(tp_level="rvw_d", tp_level_price=6060.0)
        engine = make_engine([trade])

        subscriber = DynamicLevelSubscriber(
            get_db_pool=lambda: None,
            get_trading_engine=lambda: engine,
        )
        event = LevelUpdatedEvent(
            ticker="MES",
            level_name="rvw_d",
            new_price=6065.0,
            source="RVW",
            timestamp=__import__("datetime").datetime(2026, 1, 1, 12, 0),
        )

        await subscriber.handle(event)

        # Single bracket modify call — not per-leg modifies.
        engine.bracket.request_modify.assert_awaited_once()
        call = engine.bracket.request_modify.await_args
        # The new TP price (level updated to 6065) is propagated.
        assert call.kwargs["new_tp_prices"] is not None
        assert 6065.0 in call.kwargs["new_tp_prices"]
        # No stop modify, since this event was TP-only.
        assert call.kwargs["new_stop_price"] is None

    @pytest.mark.asyncio
    async def test_stop_level_change_triggers_modify_with_new_stop(self, make_trade, make_engine):
        """A stop-anchored level change → request_modify with new_stop_price set."""
        trade = make_trade(
            tp_level="something_else",  # so TP is NOT affected
            stop_level="2dvw",
            stop_level_price=6040.0,
        )
        engine = make_engine([trade])

        subscriber = DynamicLevelSubscriber(
            get_db_pool=lambda: None,
            get_trading_engine=lambda: engine,
        )
        event = LevelUpdatedEvent(
            ticker="MES",
            level_name="2dvw",
            new_price=6045.0,
            source="RVW",
            timestamp=__import__("datetime").datetime(2026, 1, 1, 12, 0),
        )

        await subscriber.handle(event)

        engine.bracket.request_modify.assert_awaited_once()
        call = engine.bracket.request_modify.await_args
        assert call.kwargs["new_stop_price"] == 6045.0

    @pytest.mark.asyncio
    async def test_no_matching_level_does_not_modify(self, make_trade, make_engine):
        """Level updates for a level no trade is anchored to → no broker modify."""
        trade = make_trade(tp_level="rvw_d", stop_level=None)  # no stop level anchor
        engine = make_engine([trade])

        subscriber = DynamicLevelSubscriber(
            get_db_pool=lambda: None,
            get_trading_engine=lambda: engine,
        )
        event = LevelUpdatedEvent(
            ticker="MES",
            level_name="some_other_level",
            new_price=6065.0,
            source="RVW",
            timestamp=__import__("datetime").datetime(2026, 1, 1, 12, 0),
        )

        await subscriber.handle(event)

        engine.bracket.request_modify.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_trade_without_brackets_not_modified_at_broker(self, make_trade, make_engine):
        """SIM/paper trades (no brackets) → DB updated, broker untouched."""
        trade = make_trade(tp_level="rvw_d", ibkr_entry_order_id=None)
        engine = make_engine([trade])
        engine.trade_repo.trade_has_brackets = AsyncMock(return_value=False)

        subscriber = DynamicLevelSubscriber(
            get_db_pool=lambda: None,
            get_trading_engine=lambda: engine,
        )
        event = LevelUpdatedEvent(
            ticker="MES",
            level_name="rvw_d",
            new_price=6065.0,
            source="RVW",
            timestamp=__import__("datetime").datetime(2026, 1, 1, 12, 0),
        )

        await subscriber.handle(event)

        # DB-side update happened (target points/price recomputed).
        engine.trade_repo.update_trade_targets.assert_awaited()
        # But no broker modify — we never bracketed this trade.
        engine.bracket.request_modify.assert_not_awaited()
