"""Tests for the hardened position guard (_guard_close_against_ibkr_position).

Two-stage check after the SL-fill redesign:
  1. Keryx-side: find_unreflected_bracket_fills — abort if any bracket fill
     is recorded but its bracket hasn't transitioned to terminal yet.
  2. Broker-side: IBKR get_positions — abort if available qty < requested.

Failure modes (DB error, IBKR query error) now ABORT rather than proceed.

These tests use mocked repos + mocked IBKR; integration coverage of the
full path lives in test_native_brackets_sl_lifecycle.py.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from schemas.system_config import SystemConfig
from services.trading.trade_logger import disable_skip_mode, enable_skip_mode
from services.trading.trade_service import TradeService


@pytest.fixture(autouse=True)
def _skip_trade_logs():
    enable_skip_mode()
    yield
    disable_skip_mode()


def _make_ibkr(positions: list[dict] | None = None) -> MagicMock:
    ibkr = MagicMock()
    ibkr.is_connected = MagicMock(return_value=True)
    ibkr.get_positions = AsyncMock(return_value=positions or [])
    return ibkr


def _make_service(
    *,
    ibkr,
    unreflected_fills: list[dict] | None = None,
    unreflected_raises: bool = False,
) -> TradeService:
    """Build a minimal TradeService with mocked repos.trade_executions_ibkr."""
    svc = TradeService(MagicMock(), SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")
    svc.repos = MagicMock()
    svc.repos.trade_executions_ibkr = MagicMock()
    if unreflected_raises:
        svc.repos.trade_executions_ibkr.find_unreflected_bracket_fills = AsyncMock(
            side_effect=Exception("boom")
        )
    else:
        svc.repos.trade_executions_ibkr.find_unreflected_bracket_fills = AsyncMock(
            return_value=unreflected_fills or []
        )
    svc._trade_logger = MagicMock()
    svc._trade_logger.log_broker_error = AsyncMock()
    return svc


# =============================================================================
# Tests
# =============================================================================


class TestPositionGuardUnreflectedFills:
    """Stage 1: Keryx-side unreflected-fills check."""

    @pytest.mark.asyncio
    async def test_aborts_when_unreflected_bracket_fill_exists(self):
        """Bracket SL fill in trade_executions_ibkr but bracket still 'open' →
        guard returns False without querying IBKR positions.
        """
        trade_id = uuid4()
        ibkr = _make_ibkr(positions=[{"ticker": "MES", "quantity": 2}])
        unreflected = [{"order_id": 200, "side": "SLD", "quantity": 1}]
        svc = _make_service(ibkr=ibkr, unreflected_fills=unreflected)

        result = await svc._guard_close_against_ibkr_position(trade_id, "MES", "long", 2, "test")

        assert result is False
        # Stage 2 (IBKR query) must not run when stage 1 aborts.
        ibkr.get_positions.assert_not_called()
        # Operator gets a trade_logs entry.
        svc._trade_logger.log_broker_error.assert_called_once()

    @pytest.mark.asyncio
    async def test_passes_when_no_unreflected_fills_and_position_available(self):
        """No unreflected fills + IBKR shows enough qty → guard returns True."""
        trade_id = uuid4()
        ibkr = _make_ibkr(positions=[{"ticker": "MES", "quantity": 2}])
        svc = _make_service(ibkr=ibkr, unreflected_fills=[])

        result = await svc._guard_close_against_ibkr_position(trade_id, "MES", "long", 2, "test")

        assert result is True

    @pytest.mark.asyncio
    async def test_aborts_when_unreflected_fills_query_fails(self):
        """DB error on stage-1 check → ABORT (was previously: silently proceed).

        Uncertain ledger state is unsafe to close blind.
        """
        trade_id = uuid4()
        ibkr = _make_ibkr(positions=[{"ticker": "MES", "quantity": 2}])
        svc = _make_service(ibkr=ibkr, unreflected_raises=True)

        result = await svc._guard_close_against_ibkr_position(trade_id, "MES", "long", 2, "test")

        assert result is False
        ibkr.get_positions.assert_not_called()
        svc._trade_logger.log_broker_error.assert_called_once()


class TestPositionGuardIbkrQuery:
    """Stage 2: broker-side IBKR portfolio check."""

    @pytest.mark.asyncio
    async def test_aborts_when_ibkr_query_fails(self):
        """IBKR get_positions raises → ABORT (was: proceed). A close we
        can't verify is unsafe.
        """
        trade_id = uuid4()
        ibkr = MagicMock()
        ibkr.is_connected = MagicMock(return_value=True)
        ibkr.get_positions = AsyncMock(side_effect=Exception("ib gateway down"))
        svc = _make_service(ibkr=ibkr, unreflected_fills=[])

        result = await svc._guard_close_against_ibkr_position(trade_id, "MES", "long", 2, "test")

        assert result is False
        svc._trade_logger.log_broker_error.assert_called_once()

    @pytest.mark.asyncio
    async def test_aborts_when_position_insufficient(self):
        """IBKR holds less than requested → guard aborts as before."""
        trade_id = uuid4()
        ibkr = _make_ibkr(positions=[{"ticker": "MES", "quantity": 1}])  # only 1, want to close 2
        svc = _make_service(ibkr=ibkr, unreflected_fills=[])

        result = await svc._guard_close_against_ibkr_position(trade_id, "MES", "long", 2, "test")

        assert result is False

    @pytest.mark.asyncio
    async def test_aborts_when_position_flat(self):
        """IBKR shows flat → would-be-naked guard fires."""
        trade_id = uuid4()
        ibkr = _make_ibkr(positions=[])
        svc = _make_service(ibkr=ibkr, unreflected_fills=[])

        result = await svc._guard_close_against_ibkr_position(trade_id, "MES", "long", 2, "test")

        assert result is False

    @pytest.mark.asyncio
    async def test_short_close_position_reducing(self):
        """Short trade closing via BUY: IBKR holds -3 (short), closing 2 → safe."""
        trade_id = uuid4()
        ibkr = _make_ibkr(positions=[{"ticker": "MES", "quantity": -3}])
        svc = _make_service(ibkr=ibkr, unreflected_fills=[])

        result = await svc._guard_close_against_ibkr_position(trade_id, "MES", "short", 2, "test")

        assert result is True

    @pytest.mark.asyncio
    async def test_passes_when_ibkr_disconnected(self):
        """When IBKR isn't connected at all, guard is a no-op (proceed).
        This is the SIM/no-broker path; trade-state writes-only happen.
        """
        trade_id = uuid4()
        ibkr = MagicMock()
        ibkr.is_connected = MagicMock(return_value=False)
        svc = _make_service(ibkr=ibkr, unreflected_fills=[])

        result = await svc._guard_close_against_ibkr_position(trade_id, "MES", "long", 2, "test")

        assert result is True
