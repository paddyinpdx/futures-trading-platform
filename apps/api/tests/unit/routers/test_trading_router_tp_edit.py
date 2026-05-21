"""Tests for routers.trading.update_trade_price_profit_target.

Regression coverage for the production bug where a user reduced from 2 TPs
to 1 + increased TP1 quantity, got a green success toast, but IBKR
cancelled both TPs and only the SL remained. Root causes:

1. Router silently ignored bracket.request_modify failures (the broker
   rejection didn't surface to the UI).
2. With the new bracket architecture, "reduce to 1 TP" relies on
   pad_targets_with_placeholders normalizing the user's single real TP
   into [TP1, placeholder] so the OCA group keeps its 2-TP structure.

This test exercises the router → bracket boundary directly, with mocked
deps. It does NOT need the test container — point is to assert exact
arguments to bracket.request_modify and that 5xx is returned on failure.
"""

from __future__ import annotations

import json
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException

from routers.trading import update_trade_price_profit_target
from schemas.trading import PriceProfitTargetUpdate, TargetInput


def _open_long_trade_2tp(trade_id, *, quantity: int = 2, entry_price: float = 6050.0):
    """Trade dict with 2 real TPs already bracketed at IBKR."""
    targets = [
        {
            "level": "tp1",
            "points": 10.0,
            "level_price": 6060.0,
            "quantity": 1,
            "origin": "manual",
            "status": "pending",
            "order_id": 201,
        },
        {
            "level": "tp2",
            "points": 25.0,
            "level_price": 6075.0,
            "quantity": 1,
            "origin": "manual",
            "status": "pending",
            "order_id": 202,
        },
    ]
    return {
        "id": trade_id,
        "status": "open",
        "ticker": "MES",
        "direction": "long",
        "quantity": quantity,
        "remaining_quantity": quantity,
        "entry_price": Decimal(str(entry_price)),
        "exit_settings": json.dumps({"stop_loss": {"price": 6040.0}, "targets": targets}),
        "ibkr_entry_order_id": "100",
    }


def _make_repos(trade_id, trade_dict, *, has_brackets: bool = True):
    """Repos mock that returns trade_dict from get_trade_by_id and accepts updates."""
    repos = MagicMock()
    repos.trades = MagicMock()
    repos.trades.get_trade_by_id = AsyncMock(return_value=trade_dict)
    repos.trades.update_trade_targets = AsyncMock(return_value=trade_dict)
    repos.trades.trade_has_brackets = AsyncMock(return_value=has_brackets)
    repos.trade_logs = MagicMock()
    repos.trade_logs.insert = AsyncMock()
    return repos


def _make_engine(*, modify_returns: bool = True, modify_error: str | None = None):
    """BracketController.request_modify returns (success, error_str_or_none).

    `modify_error` is the failure reason — categorized by
    `_bracket_modify_http_error` in routers/trading.py to pick the HTTP
    status code (409 state / 504 timeout / 502 broker).
    """
    engine = MagicMock()
    engine.bracket = MagicMock()
    if modify_returns:
        engine.bracket.request_modify = AsyncMock(return_value=(True, None))
    else:
        engine.bracket.request_modify = AsyncMock(
            return_value=(False, modify_error or "unknown failure")
        )
    return engine


# =============================================================================
# Tests
# =============================================================================


class TestReduceTwoTpsToOne:
    """User reduces 2 TPs → 1 TP. Bracket must receive a [real, placeholder]
    price list and rebuild the OCA group atomically.

    Regression for trade 7b3813bf-96d7-4730-80a4-940699e3bac5 (production):
    user dropped TP2, raised TP1 qty, saw green toast, but IBKR cancelled
    both TPs and left only the SL. Root cause was a) router didn't propagate
    broker failure as 5xx, and b) without padding, request_modify saw only 1
    new TP price and corrupted the bracket structure.
    """

    @pytest.mark.asyncio
    @patch("routers.trading.get_event_bus")
    @patch("routers.trading.TradeLogger")
    async def test_reduce_2_to_1_pads_with_placeholder_and_calls_bracket(
        self, mock_logger_cls, mock_event_bus
    ):
        """1 user target on a qty=2 trade → bracket gets [real_price, placeholder_price]."""
        trade_id = uuid4()
        trade = _open_long_trade_2tp(trade_id, quantity=2, entry_price=6050.0)
        repos = _make_repos(trade_id, trade)
        engine = _make_engine(modify_returns=True)

        mock_logger = MagicMock()
        mock_logger.log_target_edited = AsyncMock()
        mock_logger_cls.return_value = mock_logger
        mock_event_bus.return_value = MagicMock(publish=AsyncMock())

        # User-supplied: a single TP at 8 points (=6058) with full qty=2.
        # pad_targets_with_placeholders will shave real qty to 1, add placeholder qty=1.
        body = PriceProfitTargetUpdate(
            targets=[TargetInput(points=8.0, quantity=2, level="custom")]
        )

        response = await update_trade_price_profit_target(
            trade_id=str(trade_id),
            body=body,
            repos=repos,
            engine=engine,
        )

        assert response.status == "ok"
        engine.bracket.request_modify.assert_awaited_once()
        call = engine.bracket.request_modify.await_args
        assert call.args[0] == trade_id
        new_prices = call.kwargs["new_tp_prices"]
        # Two prices passed: real + placeholder. The 2-TP-slot invariant.
        assert len(new_prices) == 2, (
            f"reduce-to-1 must still pass 2 TP prices to bracket "
            f"(real + placeholder), got {new_prices}"
        )
        # Real TP at entry+8 = 6058 must be present.
        assert 6058.0 in new_prices
        # Placeholder TP is at +1500 points → 7550.
        assert 7550.0 in new_prices

    @pytest.mark.asyncio
    @patch("routers.trading.get_event_bus")
    @patch("routers.trading.TradeLogger")
    async def test_no_live_brackets_returns_409_with_reason(self, mock_logger_cls, mock_event_bus):
        """State rejection → 409 with the actual reason in detail.

        Pre-2026-05-19 this fired a generic 502 "Broker rejected ...
        DEGRADED" toast even though the request never reached IBKR (the
        Keryx state gate rejected it). That message lied to the operator
        about what failed.
        """
        trade_id = uuid4()
        trade = _open_long_trade_2tp(trade_id, quantity=2)
        repos = _make_repos(trade_id, trade)
        engine = _make_engine(modify_returns=False, modify_error="no live brackets to modify")

        mock_logger_cls.return_value = MagicMock(log_target_edited=AsyncMock())
        mock_event_bus.return_value = MagicMock(publish=AsyncMock())

        body = PriceProfitTargetUpdate(
            targets=[TargetInput(points=8.0, quantity=2, level="custom")]
        )

        with pytest.raises(HTTPException) as exc_info:
            await update_trade_price_profit_target(
                trade_id=str(trade_id),
                body=body,
                repos=repos,
                engine=engine,
            )

        assert exc_info.value.status_code == 409
        assert "no live brackets" in exc_info.value.detail
        assert "DEGRADED" not in exc_info.value.detail
        assert "Broker rejected" not in exc_info.value.detail

    @pytest.mark.asyncio
    @patch("routers.trading.get_event_bus")
    @patch("routers.trading.TradeLogger")
    async def test_partial_broker_rejection_returns_502_and_degraded(
        self, mock_logger_cls, mock_event_bus
    ):
        """Genuine IBKR partial-failure → 502 with DEGRADED warning.

        This is the only case where "Broker rejected" is correct: some
        modifies succeeded at IBKR and others didn't, so bracket-leg state
        is inconsistent at the broker.
        """
        trade_id = uuid4()
        trade = _open_long_trade_2tp(trade_id, quantity=2)
        repos = _make_repos(trade_id, trade)
        engine = _make_engine(modify_returns=False, modify_error="2 of 4 modifies failed")

        mock_logger_cls.return_value = MagicMock(log_target_edited=AsyncMock())
        mock_event_bus.return_value = MagicMock(publish=AsyncMock())

        body = PriceProfitTargetUpdate(
            targets=[TargetInput(points=8.0, quantity=2, level="custom")]
        )

        with pytest.raises(HTTPException) as exc_info:
            await update_trade_price_profit_target(
                trade_id=str(trade_id),
                body=body,
                repos=repos,
                engine=engine,
            )

        assert exc_info.value.status_code == 502
        assert "Broker rejected" in exc_info.value.detail
        assert "DEGRADED" in exc_info.value.detail
        assert "2 of 4 modifies failed" in exc_info.value.detail

    @pytest.mark.asyncio
    @patch("routers.trading.get_event_bus")
    @patch("routers.trading.TradeLogger")
    async def test_modify_timeout_returns_504(self, mock_logger_cls, mock_event_bus):
        """Controller timeout → 504, NOT a misleading 'Broker rejected' 502."""
        trade_id = uuid4()
        trade = _open_long_trade_2tp(trade_id, quantity=2)
        repos = _make_repos(trade_id, trade)
        engine = _make_engine(
            modify_returns=False,
            modify_error="timeout waiting for IBKR modify (5000ms)",
        )

        mock_logger_cls.return_value = MagicMock(log_target_edited=AsyncMock())
        mock_event_bus.return_value = MagicMock(publish=AsyncMock())

        body = PriceProfitTargetUpdate(
            targets=[TargetInput(points=8.0, quantity=2, level="custom")]
        )

        with pytest.raises(HTTPException) as exc_info:
            await update_trade_price_profit_target(
                trade_id=str(trade_id),
                body=body,
                repos=repos,
                engine=engine,
            )

        assert exc_info.value.status_code == 504
        assert "timeout" in exc_info.value.detail.lower()

    @pytest.mark.asyncio
    @patch("routers.trading.get_event_bus")
    @patch("routers.trading.TradeLogger")
    async def test_single_price_endpoint_form_also_reduces_to_one(
        self, mock_logger_cls, mock_event_bus
    ):
        """The {price_profit_target: X} body form: also pads with placeholder.

        The UI may submit either {targets: [...]} or {price_profit_target: X}.
        The single-price form is equivalent to a single TP at qty=remaining.
        """
        trade_id = uuid4()
        trade = _open_long_trade_2tp(trade_id, quantity=2, entry_price=6050.0)
        repos = _make_repos(trade_id, trade)
        engine = _make_engine(modify_returns=True)

        mock_logger_cls.return_value = MagicMock(log_target_edited=AsyncMock())
        mock_event_bus.return_value = MagicMock(publish=AsyncMock())

        body = PriceProfitTargetUpdate(price_profit_target=Decimal("6058.0"))

        response = await update_trade_price_profit_target(
            trade_id=str(trade_id),
            body=body,
            repos=repos,
            engine=engine,
        )

        assert response.status == "ok"
        assert response.new_value == 6058.0
        engine.bracket.request_modify.assert_awaited_once()
        new_prices = engine.bracket.request_modify.await_args.kwargs["new_tp_prices"]
        assert len(new_prices) == 2
        assert 6058.0 in new_prices

    @pytest.mark.asyncio
    @patch("routers.trading.get_event_bus")
    @patch("routers.trading.TradeLogger")
    async def test_paper_trade_skips_bracket_modify(self, mock_logger_cls, mock_event_bus):
        """No brackets → DB-only update, bracket.request_modify NOT called."""
        trade_id = uuid4()
        trade = _open_long_trade_2tp(trade_id, quantity=2)
        repos = _make_repos(trade_id, trade, has_brackets=False)
        engine = _make_engine(modify_returns=True)

        mock_logger_cls.return_value = MagicMock(log_target_edited=AsyncMock())
        mock_event_bus.return_value = MagicMock(publish=AsyncMock())

        body = PriceProfitTargetUpdate(
            targets=[TargetInput(points=8.0, quantity=2, level="custom")]
        )

        response = await update_trade_price_profit_target(
            trade_id=str(trade_id),
            body=body,
            repos=repos,
            engine=engine,
        )

        assert response.status == "ok"
        # Targets persisted (DB) but broker untouched.
        repos.trades.update_trade_targets.assert_awaited()
        engine.bracket.request_modify.assert_not_awaited()

    @pytest.mark.asyncio
    @patch("routers.trading.get_event_bus")
    @patch("routers.trading.TradeLogger")
    async def test_more_than_2_targets_rejected_with_422(self, mock_logger_cls, mock_event_bus):
        """User can't add a 3rd TP via this endpoint — close & reopen instead."""
        trade_id = uuid4()
        trade = _open_long_trade_2tp(trade_id, quantity=3)
        repos = _make_repos(trade_id, trade)
        engine = _make_engine(modify_returns=True)

        mock_logger_cls.return_value = MagicMock(log_target_edited=AsyncMock())
        mock_event_bus.return_value = MagicMock(publish=AsyncMock())

        body = PriceProfitTargetUpdate(
            targets=[
                TargetInput(points=5.0, quantity=1, level="custom"),
                TargetInput(points=10.0, quantity=1, level="custom"),
                TargetInput(points=15.0, quantity=1, level="custom"),
            ]
        )

        with pytest.raises(HTTPException) as exc_info:
            await update_trade_price_profit_target(
                trade_id=str(trade_id),
                body=body,
                repos=repos,
                engine=engine,
            )

        assert exc_info.value.status_code == 422
        engine.bracket.request_modify.assert_not_awaited()
