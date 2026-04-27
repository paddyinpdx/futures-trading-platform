"""
Unit tests for routers.trading.close_trade_manually — specifically the
None-return path from engine.close_trade.

When TradeService.close_trade returns None (position-direction guard
aborted, or broker exit retry exhausted), the router must return 409
Blocked instead of crashing on `closed["pnl_pct"]`.
"""

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi.responses import JSONResponse

from routers.trading import close_trade_manually


def _open_trade(trade_id):
    """Minimal trade dict for an open MES long."""
    return {
        "id": trade_id,
        "status": "open",
        "ticker": "MES",
        "direction": "long",
        "quantity": 1,
        "remaining_quantity": 1,
        "entry_price": Decimal("6050.0"),
    }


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
