"""
Unit tests for routers.trading.close_trade_manually — specifically the
None-return path from engine.close_trade.

When TradeService.close_trade returns None (position-direction guard
aborted, or broker exit retry exhausted), the router must return 409
Blocked instead of crashing on `closed["pnl_pct"]`.
"""

import json
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi.responses import JSONResponse

from routers.trading import close_trade_manually


def _open_trade(trade_id, remaining: int = 1):
    """Minimal trade dict for an open MES long."""
    return {
        "id": trade_id,
        "status": "open",
        "ticker": "MES",
        "direction": "long",
        "quantity": remaining,
        "remaining_quantity": remaining,
        "entry_price": Decimal("6050.0"),
    }


def _repos_with_brackets(has_brackets: bool):
    """Build a repos mock with the given trade_has_brackets answer."""
    repos = MagicMock()
    repos.trades = MagicMock()
    repos.trades.trade_has_brackets = AsyncMock(return_value=has_brackets)
    return repos


@pytest.mark.asyncio
@patch("routers.trading.get_ticker_price", new_callable=AsyncMock)
@patch("routers.trading.get_trade_or_error", new_callable=AsyncMock)
async def test_close_returns_409_when_engine_returns_none(mock_get_trade, mock_get_price):
    """
    engine.close_trade returning None → router responds 409 with a clear
    message (not a 500). Regression for the position-direction guard
    interaction with the manual-close endpoint.
    """
    trade_id = uuid4()
    mock_get_trade.return_value = _open_trade(trade_id)
    mock_get_price.return_value = 6060.0

    engine = MagicMock()
    engine.close_trade = AsyncMock(return_value=None)
    repos = MagicMock()
    db = MagicMock()

    response = await close_trade_manually(
        trade_id=str(trade_id),
        quantity=None,
        db=db,
        engine=engine,
        repos=repos,
    )

    assert isinstance(response, JSONResponse)
    assert response.status_code == 409
    body = response.body.decode()
    assert "blocked" in body
    assert str(trade_id) in body


@pytest.mark.asyncio
@patch("routers.trading.get_ticker_price", new_callable=AsyncMock)
@patch("routers.trading.get_trade_or_error", new_callable=AsyncMock)
async def test_close_returns_202_when_engine_returns_closing(mock_get_trade, mock_get_price):
    """Existing 'closing' branch keeps working — sanity check for the patch."""
    trade_id = uuid4()
    mock_get_trade.return_value = _open_trade(trade_id)
    mock_get_price.return_value = 6060.0

    engine = MagicMock()
    engine.close_trade = AsyncMock(return_value={"status": "closing", "id": trade_id})

    response = await close_trade_manually(
        trade_id=str(trade_id),
        quantity=None,
        db=MagicMock(),
        engine=engine,
        repos=MagicMock(),
    )

    assert isinstance(response, JSONResponse)
    assert response.status_code == 202


@pytest.mark.asyncio
@patch("routers.trading.get_ticker_price", new_callable=AsyncMock)
@patch("routers.trading.get_trade_or_error", new_callable=AsyncMock)
async def test_close_returns_200_when_engine_returns_closed_trade(mock_get_trade, mock_get_price):
    """SIM-mode close path returns immediate closed dict — must keep returning 200."""
    trade_id = uuid4()
    mock_get_trade.return_value = _open_trade(trade_id)
    mock_get_price.return_value = 6060.0

    engine = MagicMock()
    engine.close_trade = AsyncMock(
        return_value={
            "status": "closed",
            "id": trade_id,
            "pnl_pct": 0.5,
            "pnl_dollars": 50.0,
        }
    )

    response = await close_trade_manually(
        trade_id=str(trade_id),
        quantity=None,
        db=MagicMock(),
        engine=engine,
        repos=MagicMock(),
    )

    # Plain dict response (not JSONResponse) for 200 path
    assert isinstance(response, dict)
    assert response["status"] == "closed"
    assert response["pnl_pct"] == 0.5
    assert response["pnl_dollars"] == 50.0


# =============================================================================
# Partial close — Option B from plans/naked-position-structural-fix.md §6
# =============================================================================


@pytest.mark.asyncio
@patch("routers.trading.get_ticker_price", new_callable=AsyncMock)
@patch("routers.trading.get_trade_or_error", new_callable=AsyncMock)
async def test_partial_close_bracketed_routes_to_request_partial_close(
    mock_get_trade, mock_get_price
):
    """Partial close (quantity < remaining) on a bracketed trade is now a real
    Keryx-initiated close: route to engine.request_partial_close (cancel the
    target bracket + MKT) and return 202 'partial_close_initiated'. The sim
    `partial_close_trade` path is NOT taken for bracketed trades."""
    trade_id = uuid4()
    mock_get_trade.return_value = _open_trade(trade_id, remaining=2)
    mock_get_price.return_value = 6060.0

    engine = MagicMock()
    engine.request_partial_close = AsyncMock(return_value=True)
    engine.partial_close_trade = AsyncMock()
    engine.close_trade = AsyncMock()
    repos = _repos_with_brackets(has_brackets=True)

    response = await close_trade_manually(
        trade_id=str(trade_id),
        quantity=1,
        db=MagicMock(),
        engine=engine,
        repos=repos,
    )

    assert isinstance(response, JSONResponse)
    assert response.status_code == 202
    body = json.loads(bytes(response.body))
    assert body["status"] == "partial_close_initiated"
    assert body["quantity_closing"] == 1
    engine.request_partial_close.assert_awaited_once()
    assert engine.request_partial_close.await_args.args[1] == 1
    assert engine.request_partial_close.await_args.kwargs["exit_reason"] == "operator_partial"
    engine.partial_close_trade.assert_not_called()
    engine.close_trade.assert_not_called()


@pytest.mark.asyncio
@patch("routers.trading.get_ticker_price", new_callable=AsyncMock)
@patch("routers.trading.get_trade_or_error", new_callable=AsyncMock)
async def test_partial_close_bracketed_blocked_returns_409(mock_get_trade, mock_get_price):
    """request_partial_close returning False (fail-closed placement guard:
    position mismatch / broker order failed) → router responds 409 Blocked."""
    trade_id = uuid4()
    mock_get_trade.return_value = _open_trade(trade_id, remaining=2)
    mock_get_price.return_value = 6060.0

    engine = MagicMock()
    engine.request_partial_close = AsyncMock(return_value=False)
    repos = _repos_with_brackets(has_brackets=True)

    response = await close_trade_manually(
        trade_id=str(trade_id),
        quantity=1,
        db=MagicMock(),
        engine=engine,
        repos=repos,
    )

    assert isinstance(response, JSONResponse)
    assert response.status_code == 409
    assert json.loads(bytes(response.body))["status"] == "blocked"


@pytest.mark.asyncio
@patch("routers.trading.get_ticker_price", new_callable=AsyncMock)
@patch("routers.trading.get_trade_or_error", new_callable=AsyncMock)
async def test_partial_close_bracketed_misaligned_propagates_409(mock_get_trade, mock_get_price):
    """A misaligned slice surfaces PartialCloseMisalignedError (409) from the
    engine — the router lets it propagate to the global handler."""
    from utils.exceptions import PartialCloseMisalignedError

    trade_id = uuid4()
    mock_get_trade.return_value = _open_trade(trade_id, remaining=2)
    mock_get_price.return_value = 6060.0

    engine = MagicMock()
    engine.request_partial_close = AsyncMock(side_effect=PartialCloseMisalignedError(trade_id, 1))
    repos = _repos_with_brackets(has_brackets=True)

    with pytest.raises(PartialCloseMisalignedError):
        await close_trade_manually(
            trade_id=str(trade_id),
            quantity=1,
            db=MagicMock(),
            engine=engine,
            repos=repos,
        )


@pytest.mark.asyncio
@patch("routers.trading.get_ticker_price", new_callable=AsyncMock)
@patch("routers.trading.get_trade_or_error", new_callable=AsyncMock)
async def test_partial_close_allowed_for_non_bracketed_trade(mock_get_trade, mock_get_price):
    """Partial close still works on non-bracketed trades (backtests, SIM,
    legacy non-bracket rows). The rejection is scoped to live-IBKR brackets.
    """
    trade_id = uuid4()
    mock_get_trade.return_value = _open_trade(trade_id, remaining=2)
    mock_get_price.return_value = 6060.0

    engine = MagicMock()
    engine.partial_close_trade = AsyncMock(
        return_value={"pnl_dollars": 10.0, "remaining_quantity": 1}
    )
    repos = _repos_with_brackets(has_brackets=False)

    response = await close_trade_manually(
        trade_id=str(trade_id),
        quantity=1,
        db=MagicMock(),
        engine=engine,
        repos=repos,
    )

    assert isinstance(response, dict)
    assert response["status"] == "partial_close"
    assert response["quantity_closed"] == 1
    engine.partial_close_trade.assert_awaited_once()


@pytest.mark.asyncio
@patch("routers.trading.get_ticker_price", new_callable=AsyncMock)
@patch("routers.trading.get_trade_or_error", new_callable=AsyncMock)
async def test_full_close_not_affected_for_bracketed_trade(mock_get_trade, mock_get_price):
    """Full close (no quantity, or quantity == remaining) on a bracketed
    trade still goes through `engine.close_trade` — the bracket-aware close
    path handles it correctly. Only true partial close is rejected.
    """
    trade_id = uuid4()
    mock_get_trade.return_value = _open_trade(trade_id, remaining=2)
    mock_get_price.return_value = 6060.0

    engine = MagicMock()
    engine.close_trade = AsyncMock(return_value={"status": "closing", "id": trade_id})
    engine.partial_close_trade = AsyncMock()
    repos = _repos_with_brackets(has_brackets=True)

    # quantity=None (full close)
    response = await close_trade_manually(
        trade_id=str(trade_id),
        quantity=None,
        db=MagicMock(),
        engine=engine,
        repos=repos,
    )
    assert isinstance(response, JSONResponse)
    assert response.status_code == 202
    engine.partial_close_trade.assert_not_called()
