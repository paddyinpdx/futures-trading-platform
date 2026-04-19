"""
Unit tests for _close_opposing_trades source filtering.

Verifies source-family isolation: REV/REVM/FVGREV only close each other,
MAC only closes MAC. Both the subscriber path (close_opposing_for_rev_exit,
close_opposing_mac_trades) and the _create_trade path (which delegates to
_close_opposing_trades with a source_filter) are covered.
"""

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

pydantic = pytest.importorskip("pydantic", reason="pydantic required")


def _make_trade(direction: str, alert_source: str) -> dict:
    """Create a minimal trade dict as returned by get_open_trades."""
    return {
        "id": uuid4(),
        "direction": direction,
        "alert_source": alert_source,
        "ticker": "MNQ",
        "entry_price": 24000.0,
        "status": "open",
    }


@pytest.fixture
def service():
    """Create a TradeService with mocked dependencies."""
    from schemas.system_config import SystemConfig
    from services.trading.trade_service import TradeService

    svc = TradeService(MagicMock(), SystemConfig())
    svc.repos = MagicMock()
    svc.repos.trades = AsyncMock()
    svc.repos.trades.get_open_trades_by_ticker = AsyncMock(return_value=[])
    svc.repos.trade_logs = AsyncMock()
    svc.repos.trade_logs.insert = AsyncMock(return_value=uuid4())
    svc.price_provider = AsyncMock()
    svc.price_provider.get_price = AsyncMock(return_value=24300.0)
    svc.close_trade = AsyncMock(return_value={"id": uuid4(), "status": "closed"})
    return svc


# =============================================================================
# Subscriber path: close_opposing_for_rev_exit (exit-only REV)
# =============================================================================


class TestRevExitDoesNotCloseMAC:
    """REV direction_change must not close MAC trades."""

    @pytest.mark.asyncio
    async def test_rev_exit_skips_mac_trade(self, service):
        """A bullish REV should close opposing short REV/FVGREV but NOT short MAC."""
        mac_trade = _make_trade("short", "MAC")
        rev_trade = _make_trade("short", "REV")
        fvgrev_trade = _make_trade("short", "FVGREV")

        service.repos.trades.get_open_trades_by_ticker.return_value = [
            mac_trade,
            rev_trade,
            fvgrev_trade,
        ]

        closed = await service.close_opposing_for_rev_exit(
            ticker="MNQ",
            direction="bullish",
            source="REV",
        )

        assert closed == 2
        closed_ids = {call.args[0] for call in service.close_trade.call_args_list}
        assert rev_trade["id"] in closed_ids
        assert fvgrev_trade["id"] in closed_ids
        assert mac_trade["id"] not in closed_ids

    @pytest.mark.asyncio
    async def test_rev_exit_closes_revm_trade(self, service):
        """REVM trades should also be closed by REV exit."""
        revm_trade = _make_trade("short", "REVM")
        service.repos.trades.get_open_trades_by_ticker.return_value = [revm_trade]

        closed = await service.close_opposing_for_rev_exit(
            ticker="MNQ",
            direction="bullish",
            source="REV",
        )

        assert closed == 1
        service.close_trade.assert_called_once_with(
            revm_trade["id"],
            24300.0,
            "rev_direction_change",
            time_context=None,
            closed_by_ref=None,
        )

    @pytest.mark.asyncio
    async def test_rev_exit_no_opposing_trades(self, service):
        """No open trades → 0 closed, no errors."""
        service.repos.trades.get_open_trades_by_ticker.return_value = []

        closed = await service.close_opposing_for_rev_exit(
            ticker="MNQ",
            direction="bullish",
            source="REV",
        )

        assert closed == 0
        service.close_trade.assert_not_called()

    @pytest.mark.asyncio
    async def test_rev_exit_ignores_same_direction(self, service):
        """REV exit should not close trades in the same direction."""
        same_dir_rev = _make_trade("long", "REV")
        same_dir_mac = _make_trade("long", "MAC")
        service.repos.trades.get_open_trades_by_ticker.return_value = [
            same_dir_rev,
            same_dir_mac,
        ]

        closed = await service.close_opposing_for_rev_exit(
            ticker="MNQ",
            direction="bullish",
            source="REV",
        )

        assert closed == 0
        service.close_trade.assert_not_called()


# =============================================================================
# Subscriber path: close_opposing_mac_trades
# =============================================================================


class TestMACExitOnlyClosesMAC:
    """MAC direction_change must only close other MAC trades."""

    @pytest.mark.asyncio
    async def test_mac_exit_closes_only_mac(self, service):
        """A bullish MAC should close opposing short MAC but NOT REV/FVGREV."""
        mac_trade = _make_trade("short", "MAC")
        rev_trade = _make_trade("short", "REV")
        fvgrev_trade = _make_trade("short", "FVGREV")

        service.repos.trades.get_open_trades_by_ticker.return_value = [
            mac_trade,
            rev_trade,
            fvgrev_trade,
        ]

        closed = await service.close_opposing_mac_trades(
            ticker="MNQ",
            direction="bullish",
        )

        assert closed == 1
        service.close_trade.assert_called_once_with(
            mac_trade["id"],
            24300.0,
            "mac_direction_change",
            time_context=None,
            closed_by_ref=None,
        )

    @pytest.mark.asyncio
    async def test_mac_exit_multiple_mac_trades(self, service):
        """Multiple opposing MAC trades should all be closed."""
        mac1 = _make_trade("short", "MAC")
        mac2 = _make_trade("short", "MAC")
        service.repos.trades.get_open_trades_by_ticker.return_value = [mac1, mac2]

        closed = await service.close_opposing_mac_trades(
            ticker="MNQ",
            direction="bullish",
        )

        assert closed == 2


# =============================================================================
# _close_opposing_trades with set-based source_filter
# (This is the path used by _create_trade when opening a new trade)
# =============================================================================


class TestFvgrevClosesOppositeFvgrev:
    """FVGREV must close opposing FVGREV trades (not just REV/REVM)."""

    @pytest.mark.asyncio
    async def test_fvgrev_is_in_reversal_sources(self):
        """FVGREV must be included in REVERSAL_SOURCES constant."""
        from constants.market import REVERSAL_SOURCES

        assert "FVGREV" in REVERSAL_SOURCES

    @pytest.mark.asyncio
    async def test_fvgrev_closes_opposing_fvgrev(self, service):
        """New bullish FVGREV must close opposing short FVGREV trade."""
        from constants.market import REVERSAL_SOURCES

        fvgrev_short = _make_trade("short", "FVGREV")
        service.repos.trades.get_open_trades_by_ticker.return_value = [fvgrev_short]

        closed = await service._close_opposing_trades(
            ticker="MNQ",
            direction="bullish",
            source_filter=REVERSAL_SOURCES,
        )

        assert len(closed) == 1
        service.close_trade.assert_called_once_with(
            fvgrev_short["id"],
            24300.0,
            "direction_change",
            time_context=None,
            closed_by_ref=None,
        )

    @pytest.mark.asyncio
    async def test_fvgrev_closes_rev_and_fvgrev_but_not_mac(self, service):
        """FVGREV using REVERSAL_SOURCES closes REV+FVGREV but not MAC."""
        from constants.market import REVERSAL_SOURCES

        rev_trade = _make_trade("short", "REV")
        fvgrev_trade = _make_trade("short", "FVGREV")
        mac_trade = _make_trade("short", "MAC")

        service.repos.trades.get_open_trades_by_ticker.return_value = [
            rev_trade,
            fvgrev_trade,
            mac_trade,
        ]

        closed = await service._close_opposing_trades(
            ticker="MNQ",
            direction="bullish",
            source_filter=REVERSAL_SOURCES,
        )

        assert len(closed) == 2
        closed_ids = {call.args[0] for call in service.close_trade.call_args_list}
        assert rev_trade["id"] in closed_ids
        assert fvgrev_trade["id"] in closed_ids
        assert mac_trade["id"] not in closed_ids


class TestCloseOpposingTradesWithSetFilter:
    """_close_opposing_trades with a set of allowed sources (used by _create_trade)."""

    @pytest.mark.asyncio
    async def test_fvgrev_opening_does_not_close_mac(self, service):
        """When FVGREV opens a trade, opposing MAC trades must survive.

        This is the exact bug scenario: FVGREV fires bullish, _create_trade
        calls _close_opposing_trades with source_filter={"REV","REVM","FVGREV"}.
        A short MAC trade should NOT be closed.
        """
        mac_trade = _make_trade("short", "MAC")
        rev_trade = _make_trade("short", "REV")

        service.repos.trades.get_open_trades_by_ticker.return_value = [
            mac_trade,
            rev_trade,
        ]

        closed = await service._close_opposing_trades(
            ticker="MNQ",
            direction="bullish",
            source_filter=frozenset({"REV", "REVM", "FVGREV"}),
        )

        assert len(closed) == 1
        service.close_trade.assert_called_once_with(
            rev_trade["id"],
            24300.0,
            "direction_change",
            time_context=None,
            closed_by_ref=None,
        )

    @pytest.mark.asyncio
    async def test_rev_opening_closes_fvgrev_but_not_mac(self, service):
        """When REV opens a trade, it closes FVGREV but not MAC."""
        mac_trade = _make_trade("short", "MAC")
        fvgrev_trade = _make_trade("short", "FVGREV")

        service.repos.trades.get_open_trades_by_ticker.return_value = [
            mac_trade,
            fvgrev_trade,
        ]

        closed = await service._close_opposing_trades(
            ticker="MNQ",
            direction="bullish",
            source_filter=frozenset({"REV", "REVM", "FVGREV"}),
        )

        assert len(closed) == 1
        service.close_trade.assert_called_once_with(
            fvgrev_trade["id"],
            24300.0,
            "direction_change",
            time_context=None,
            closed_by_ref=None,
        )

    @pytest.mark.asyncio
    async def test_mac_opening_does_not_close_rev_or_fvgrev(self, service):
        """When MAC opens a trade, opposing REV/FVGREV trades must survive."""
        rev_trade = _make_trade("short", "REV")
        fvgrev_trade = _make_trade("short", "FVGREV")
        mac_trade = _make_trade("short", "MAC")

        service.repos.trades.get_open_trades_by_ticker.return_value = [
            rev_trade,
            fvgrev_trade,
            mac_trade,
        ]

        closed = await service._close_opposing_trades(
            ticker="MNQ",
            direction="bullish",
            source_filter=frozenset({"MAC"}),
        )

        assert len(closed) == 1
        service.close_trade.assert_called_once_with(
            mac_trade["id"],
            24300.0,
            "direction_change",
            time_context=None,
            closed_by_ref=None,
        )

    @pytest.mark.asyncio
    async def test_no_filter_closes_all_sources(self, service):
        """With no source_filter (unknown source), all opposing trades are closed."""
        mac_trade = _make_trade("short", "MAC")
        rev_trade = _make_trade("short", "REV")
        fvgrev_trade = _make_trade("short", "FVGREV")

        service.repos.trades.get_open_trades_by_ticker.return_value = [
            mac_trade,
            rev_trade,
            fvgrev_trade,
        ]

        closed = await service._close_opposing_trades(
            ticker="MNQ",
            direction="bullish",
            source_filter=None,
        )

        assert len(closed) == 3

    @pytest.mark.asyncio
    async def test_mixed_directions_only_closes_opposing(self, service):
        """Source filter + direction filter work together correctly."""
        opposing_mac = _make_trade("short", "MAC")
        same_dir_mac = _make_trade("long", "MAC")
        opposing_rev = _make_trade("short", "REV")

        service.repos.trades.get_open_trades_by_ticker.return_value = [
            opposing_mac,
            same_dir_mac,
            opposing_rev,
        ]

        closed = await service._close_opposing_trades(
            ticker="MNQ",
            direction="bullish",
            source_filter=frozenset({"MAC"}),
        )

        assert len(closed) == 1
        service.close_trade.assert_called_once_with(
            opposing_mac["id"],
            24300.0,
            "direction_change",
            time_context=None,
            closed_by_ref=None,
        )


# =============================================================================
# Subscriber path: close_opposing_for_power_exit (PWR/ORB/VREV/RCLM family)
# =============================================================================
# Mirrors the REV exit tests for the POWER_FAMILY introduced in v0.21.
# The contract:
#  - Always closes opposing POWER_FAMILY trades (mutual close — currently {"PWR"})
#  - Only closes opposing FVGREV when include_fvgrev=True
#  - Never touches REV/REVM/MAC trades
#  - Never touches same-direction trades
#  - Uses reason "power_direction_change" so logs/exit_breakdown can distinguish


class TestPowerExitMutualClose:
    """POWER_FAMILY trades close each other (currently {"PWR"} only)."""

    @pytest.mark.asyncio
    async def test_pwr_closes_opposing_pwr(self, service):
        """A bullish PWR closes any opposing short PWR trade."""
        pwr_short = _make_trade("short", "PWR")
        service.repos.trades.get_open_trades_by_ticker.return_value = [pwr_short]

        closed = await service.close_opposing_for_power_exit(
            ticker="MNQ",
            direction="bullish",
            source="PWR",
        )

        assert closed == 1
        service.close_trade.assert_called_once_with(
            pwr_short["id"],
            24300.0,
            "power_direction_change",
            time_context=None,
            closed_by_ref=None,
        )

    @pytest.mark.asyncio
    async def test_pwr_skips_same_direction(self, service):
        """Same-direction PWR is not closed."""
        same_dir_pwr = _make_trade("long", "PWR")
        service.repos.trades.get_open_trades_by_ticker.return_value = [same_dir_pwr]

        closed = await service.close_opposing_for_power_exit(
            ticker="MNQ",
            direction="bullish",
            source="PWR",
        )

        assert closed == 0
        service.close_trade.assert_not_called()


class TestPowerExitFvgrevGating:
    """include_fvgrev controls whether FVGREV trades are closed."""

    @pytest.mark.asyncio
    async def test_pwr_does_not_close_fvgrev_by_default(self, service):
        """include_fvgrev=False: FVGREV trade survives an opposing PWR exit."""
        fvgrev_short = _make_trade("short", "FVGREV")
        pwr_short = _make_trade("short", "PWR")

        service.repos.trades.get_open_trades_by_ticker.return_value = [
            fvgrev_short,
            pwr_short,
        ]

        closed = await service.close_opposing_for_power_exit(
            ticker="MNQ",
            direction="bullish",
            source="PWR",
            include_fvgrev=False,
        )

        # Only PWR closed; FVGREV untouched
        assert closed == 1
        closed_ids = {call.args[0] for call in service.close_trade.call_args_list}
        assert pwr_short["id"] in closed_ids
        assert fvgrev_short["id"] not in closed_ids

    @pytest.mark.asyncio
    async def test_pwr_closes_fvgrev_when_include_fvgrev_true(self, service):
        """include_fvgrev=True: opposing FVGREV trade is closed alongside PWR."""
        fvgrev_short = _make_trade("short", "FVGREV")
        pwr_short = _make_trade("short", "PWR")

        service.repos.trades.get_open_trades_by_ticker.return_value = [
            fvgrev_short,
            pwr_short,
        ]

        closed = await service.close_opposing_for_power_exit(
            ticker="MNQ",
            direction="bullish",
            source="PWR",
            include_fvgrev=True,
        )

        assert closed == 2
        closed_ids = {call.args[0] for call in service.close_trade.call_args_list}
        assert pwr_short["id"] in closed_ids
        assert fvgrev_short["id"] in closed_ids


class TestPowerExitFamilyIsolation:
    """POWER exits never touch REV, REVM, MAC."""

    @pytest.mark.asyncio
    async def test_pwr_does_not_close_rev_revm_or_mac(self, service):
        """An opposing PWR closes PWR (and FVGREV if gated on), but never REV/REVM/MAC."""
        rev_trade = _make_trade("short", "REV")
        revm_trade = _make_trade("short", "REVM")
        mac_trade = _make_trade("short", "MAC")
        pwr_trade = _make_trade("short", "PWR")

        service.repos.trades.get_open_trades_by_ticker.return_value = [
            rev_trade,
            revm_trade,
            mac_trade,
            pwr_trade,
        ]

        closed = await service.close_opposing_for_power_exit(
            ticker="MNQ",
            direction="bullish",
            source="PWR",
            include_fvgrev=True,  # even with FVGREV gating on, REV/REVM/MAC untouched
        )

        assert closed == 1
        closed_ids = {call.args[0] for call in service.close_trade.call_args_list}
        assert pwr_trade["id"] in closed_ids
        for other in (rev_trade, revm_trade, mac_trade):
            assert other["id"] not in closed_ids


class TestPowerExitNoTrades:
    """Edge cases — no open trades, no opposing trades."""

    @pytest.mark.asyncio
    async def test_no_open_trades(self, service):
        """Empty open trades list → 0 closed, no errors."""
        service.repos.trades.get_open_trades_by_ticker.return_value = []

        closed = await service.close_opposing_for_power_exit(
            ticker="MNQ",
            direction="bullish",
            source="PWR",
        )

        assert closed == 0
        service.close_trade.assert_not_called()
