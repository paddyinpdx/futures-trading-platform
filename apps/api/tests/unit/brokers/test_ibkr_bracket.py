"""Unit tests for IBKRClient.place_bracket_order.

ib_async is the external broker boundary (mocked at import time in
tests/unit/brokers/conftest.py). We verify the arguments Keryx hands to
the ib_async Order constructors and to ib.placeOrder: OCA group +
ocaType=2 on the exit legs (parent stays independent), all transmit=True,
GTC/outsideRth, tick rounding, etc.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from brokers.ibkr.client import IBKRClient


# =============================================================================
# Fixtures
# =============================================================================


def _make_order_side_effect(order_type: str):
    """Factory producing a mock-Order whose kwargs are exposed as attributes.

    The client code reads order.orderId after construction (to key _orders),
    so we wire that through. call_args on the class mock captures the
    caller's positional/keyword args for assertions.
    """

    def factory(*args, **kwargs):
        m = MagicMock()
        m.orderId = kwargs.get("orderId", 0)
        m.parentId = kwargs.get("parentId", 0)
        m.transmit = kwargs.get("transmit")
        m.outsideRth = kwargs.get("outsideRth")
        m.tif = kwargs.get("tif")
        m.ocaGroup = kwargs.get("ocaGroup")
        m.ocaType = kwargs.get("ocaType")
        m.action = args[0] if args else None
        m.totalQuantity = args[1] if len(args) > 1 else None
        m.orderType = order_type
        if order_type == "LMT":
            m.lmtPrice = args[2] if len(args) > 2 else None
        elif order_type == "STP":
            m.auxPrice = args[2] if len(args) > 2 else None
        return m

    return factory


@pytest.fixture
def patched_orders():
    """Patch MarketOrder/LimitOrder/StopOrder in the client module.

    Yields a dict of class mocks for kwargs inspection.
    """
    with (
        patch(
            "brokers.ibkr.client.MarketOrder",
            MagicMock(side_effect=_make_order_side_effect("MKT")),
        ) as mkt,
        patch(
            "brokers.ibkr.client.LimitOrder",
            MagicMock(side_effect=_make_order_side_effect("LMT")),
        ) as lmt,
        patch(
            "brokers.ibkr.client.StopOrder",
            MagicMock(side_effect=_make_order_side_effect("STP")),
        ) as stp,
    ):
        yield {"MarketOrder": mkt, "LimitOrder": lmt, "StopOrder": stp}


@pytest.fixture
def mock_ib():
    ib = MagicMock()
    ib.isConnected.return_value = True
    ib.connectAsync = AsyncMock()
    ib.qualifyContractsAsync = AsyncMock()
    ib.reqMktData = MagicMock()
    ib.reqOpenOrdersAsync = AsyncMock(return_value=[])
    ib.disconnect = MagicMock()
    ib.disconnectedEvent = MagicMock()
    ib.placeOrder = MagicMock()
    ib.cancelOrder = MagicMock()
    ib.client = MagicMock()
    # Sequential orderIds: parent=1001, stop=1002, tp1=1003, tp2=1004
    ib.client.getReqId = MagicMock(side_effect=[1001, 1002, 1003, 1004])
    return ib


@pytest.fixture
def client(mock_ib):
    with patch("brokers.ibkr.client.IB", return_value=mock_ib):
        c = IBKRClient(host="localhost", port=4002, client_id=1)
    return c


def make_ib_trade(order_id: int):
    t = MagicMock()
    t.order = MagicMock()
    t.order.orderId = order_id
    t.orderStatus = MagicMock()
    t.orderStatus.status = "PreSubmitted"
    t.contract = MagicMock()
    return t


@pytest.fixture
def connected_client(client, mock_ib):
    client._connected = True
    client._qualified_contracts["MNQ"] = MagicMock()

    def _place(_contract, order):
        return make_ib_trade(order_id=int(order.orderId))

    mock_ib.placeOrder.side_effect = _place
    return client


def _tp_slots():
    return (
        {"price": 20030.0, "quantity": 1, "level": "rvw_w", "target_index": 0},
        {"price": 20060.0, "quantity": 1, "level": "pdh", "target_index": 1},
    )


_TEST_OCA = "kx_test0001"


# =============================================================================
# Success paths
# =============================================================================


class TestPlaceBracketOrderSuccess:
    @pytest.mark.asyncio
    async def test_returns_ok_with_all_order_ids(self, connected_client, patched_orders):
        result = await connected_client.place_bracket_order(
            ticker="MNQ",
            direction="long",
            quantity=2,
            entry_type="market",
            stop_price=19990.0,
            tp_slots=_tp_slots(),
            oca_group=_TEST_OCA,
        )

        assert result["ok"] is True
        assert result["error"] is None
        assert result["entry_order_id"] == 1001
        assert result["stop_order_id"] == 1002
        assert set(result["tp_order_ids"].keys()) == {"1003", "1004"}

    @pytest.mark.asyncio
    async def test_tp_order_ids_preserve_metadata_shape(self, connected_client, patched_orders):
        """Shape must match trade_repo.update_tp_order_ids contract."""
        result = await connected_client.place_bracket_order(
            ticker="MNQ",
            direction="long",
            quantity=2,
            entry_type="market",
            stop_price=19990.0,
            tp_slots=_tp_slots(),
            oca_group=_TEST_OCA,
        )

        assert result["tp_order_ids"]["1003"] == {
            "target_index": 0,
            "level": "rvw_w",
            "quantity": 1,
        }
        assert result["tp_order_ids"]["1004"] == {
            "target_index": 1,
            "level": "pdh",
            "quantity": 1,
        }

    @pytest.mark.asyncio
    async def test_places_exactly_four_orders(self, connected_client, mock_ib, patched_orders):
        await connected_client.place_bracket_order(
            ticker="MNQ",
            direction="long",
            quantity=2,
            entry_type="market",
            stop_price=19990.0,
            tp_slots=_tp_slots(),
            oca_group=_TEST_OCA,
        )

        assert mock_ib.placeOrder.call_count == 4

    @pytest.mark.asyncio
    async def test_all_legs_transmit_true(self, connected_client, patched_orders):
        """Each leg is independent under OCA — every order is transmit=True."""
        await connected_client.place_bracket_order(
            ticker="MNQ",
            direction="long",
            quantity=2,
            entry_type="market",
            stop_price=19990.0,
            tp_slots=_tp_slots(),
            oca_group=_TEST_OCA,
        )

        assert patched_orders["MarketOrder"].call_args.kwargs["transmit"] is True
        assert patched_orders["StopOrder"].call_args.kwargs["transmit"] is True
        for lmt_call in patched_orders["LimitOrder"].call_args_list:
            assert lmt_call.kwargs["transmit"] is True

    @pytest.mark.asyncio
    async def test_parent_outside_oca_children_share_oca(self, connected_client, patched_orders):
        """Exit legs share the OCA group with ocaType=2; parent stays independent."""
        await connected_client.place_bracket_order(
            ticker="MNQ",
            direction="long",
            quantity=2,
            entry_type="market",
            stop_price=19990.0,
            tp_slots=_tp_slots(),
            oca_group=_TEST_OCA,
        )

        parent_kwargs = patched_orders["MarketOrder"].call_args.kwargs
        assert parent_kwargs["ocaGroup"] == "", "parent must NOT join the OCA group"
        assert parent_kwargs["ocaType"] == 0

        stp = patched_orders["StopOrder"].call_args.kwargs
        assert stp["ocaGroup"] == _TEST_OCA
        assert stp["ocaType"] == 2

        for lmt_call in patched_orders["LimitOrder"].call_args_list:
            assert lmt_call.kwargs["ocaGroup"] == _TEST_OCA
            assert lmt_call.kwargs["ocaType"] == 2

    @pytest.mark.asyncio
    async def test_children_have_gtc_and_outside_rth(self, connected_client, patched_orders):
        await connected_client.place_bracket_order(
            ticker="MNQ",
            direction="long",
            quantity=2,
            entry_type="market",
            stop_price=19990.0,
            tp_slots=_tp_slots(),
            oca_group=_TEST_OCA,
        )

        stp = patched_orders["StopOrder"].call_args.kwargs
        assert stp["tif"] == "GTC"
        assert stp["outsideRth"] is True

        for lmt_call in patched_orders["LimitOrder"].call_args_list:
            assert lmt_call.kwargs["tif"] == "GTC"
            assert lmt_call.kwargs["outsideRth"] is True

    @pytest.mark.asyncio
    async def test_long_direction_buy_parent_sell_children(self, connected_client, patched_orders):
        await connected_client.place_bracket_order(
            ticker="MNQ",
            direction="long",
            quantity=2,
            entry_type="market",
            stop_price=19990.0,
            tp_slots=_tp_slots(),
            oca_group=_TEST_OCA,
        )

        mkt_args = patched_orders["MarketOrder"].call_args.args
        stp_args = patched_orders["StopOrder"].call_args.args
        lmt_calls = patched_orders["LimitOrder"].call_args_list

        assert mkt_args[0] == "BUY", "long parent = BUY"
        assert stp_args[0] == "SELL", "long stop = SELL"
        for lmt_call in lmt_calls:
            assert lmt_call.args[0] == "SELL", "long tp = SELL"

    @pytest.mark.asyncio
    async def test_short_direction_sell_parent_buy_children(self, connected_client, patched_orders):
        await connected_client.place_bracket_order(
            ticker="MNQ",
            direction="short",
            quantity=2,
            entry_type="market",
            stop_price=20100.0,
            tp_slots=_tp_slots(),
            oca_group=_TEST_OCA,
        )

        assert patched_orders["MarketOrder"].call_args.args[0] == "SELL"
        assert patched_orders["StopOrder"].call_args.args[0] == "BUY"
        for lmt_call in patched_orders["LimitOrder"].call_args_list:
            assert lmt_call.args[0] == "BUY"

    @pytest.mark.asyncio
    async def test_market_entry_uses_marketorder(self, connected_client, patched_orders):
        await connected_client.place_bracket_order(
            ticker="MNQ",
            direction="long",
            quantity=2,
            entry_type="market",
            stop_price=19990.0,
            tp_slots=_tp_slots(),
            oca_group=_TEST_OCA,
        )

        patched_orders["MarketOrder"].assert_called_once()
        # LimitOrder called only for TPs, not parent
        assert patched_orders["LimitOrder"].call_count == 2

    @pytest.mark.asyncio
    async def test_limit_entry_uses_limitorder_with_gtc(self, connected_client, patched_orders):
        await connected_client.place_bracket_order(
            ticker="MNQ",
            direction="long",
            quantity=2,
            entry_type="limit",
            stop_price=19990.0,
            tp_slots=_tp_slots(),
            entry_limit_price=20000.0,
            oca_group=_TEST_OCA,
        )

        patched_orders["MarketOrder"].assert_not_called()
        # LimitOrder called 3 times: parent + tp1 + tp2
        assert patched_orders["LimitOrder"].call_count == 3

        parent_call = patched_orders["LimitOrder"].call_args_list[0]
        assert parent_call.args[0] == "BUY"
        assert parent_call.args[2] == 20000.0, "limit price"
        assert parent_call.kwargs["tif"] == "GTC"
        assert parent_call.kwargs["outsideRth"] is True
        assert parent_call.kwargs["transmit"] is True

    @pytest.mark.asyncio
    async def test_prices_are_tick_rounded(self, connected_client, patched_orders):
        """MNQ tick=0.25; unrounded 19990.30 → 19990.25, 20030.12 → 20030.00."""
        await connected_client.place_bracket_order(
            ticker="MNQ",
            direction="long",
            quantity=2,
            entry_type="market",
            stop_price=19990.30,
            tp_slots=(
                {"price": 20030.12, "quantity": 1, "level": "rvw_w", "target_index": 0},
                {"price": 20060.70, "quantity": 1, "level": "pdh", "target_index": 1},
            ),
            oca_group=_TEST_OCA,
        )

        stp_args = patched_orders["StopOrder"].call_args.args
        assert stp_args[2] == 19990.25, "stop price tick-rounded"

        lmt_calls = patched_orders["LimitOrder"].call_args_list
        assert lmt_calls[0].args[2] == 20030.00
        assert lmt_calls[1].args[2] == 20060.75

    @pytest.mark.asyncio
    async def test_orders_cached_in_tracking_dict(self, connected_client, patched_orders):
        await connected_client.place_bracket_order(
            ticker="MNQ",
            direction="long",
            quantity=2,
            entry_type="market",
            stop_price=19990.0,
            tp_slots=_tp_slots(),
            oca_group=_TEST_OCA,
        )

        assert 1001 in connected_client._orders
        assert 1002 in connected_client._orders
        assert 1003 in connected_client._orders
        assert 1004 in connected_client._orders

    @pytest.mark.asyncio
    async def test_tp_quantities_come_from_slots(self, connected_client, patched_orders):
        """TPs reflect per-slot quantity, not parent quantity."""
        tp_slots = (
            {"price": 20030.0, "quantity": 2, "level": "rvw_w", "target_index": 0},
            {"price": 20060.0, "quantity": 3, "level": "pdh", "target_index": 1},
        )
        await connected_client.place_bracket_order(
            ticker="MNQ",
            direction="long",
            quantity=5,
            entry_type="market",
            stop_price=19990.0,
            tp_slots=tp_slots,
            oca_group=_TEST_OCA,
        )

        mkt_args = patched_orders["MarketOrder"].call_args.args
        stp_args = patched_orders["StopOrder"].call_args.args
        lmt_calls = patched_orders["LimitOrder"].call_args_list

        assert mkt_args[1] == 5, "parent qty = 5"
        assert stp_args[1] == 5, "stop covers full parent qty"
        assert lmt_calls[0].args[1] == 2
        assert lmt_calls[1].args[1] == 3


# =============================================================================
# Validation errors (invariant enforcement inside place_bracket_order)
# =============================================================================


class TestPlaceBracketOrderValidation:
    @pytest.mark.asyncio
    async def test_zero_tp_slots_raises(self, connected_client, patched_orders):
        with pytest.raises(ValueError, match="exactly 2 TP"):
            await connected_client.place_bracket_order(
                ticker="MNQ",
                direction="long",
                quantity=2,
                entry_type="market",
                stop_price=19990.0,
                tp_slots=(),
                oca_group=_TEST_OCA,
            )

    @pytest.mark.asyncio
    async def test_one_tp_slot_raises(self, connected_client, patched_orders):
        with pytest.raises(ValueError, match="exactly 2 TP"):
            await connected_client.place_bracket_order(
                ticker="MNQ",
                direction="long",
                quantity=2,
                entry_type="market",
                stop_price=19990.0,
                tp_slots=(_tp_slots()[0],),
                oca_group=_TEST_OCA,
            )

    @pytest.mark.asyncio
    async def test_three_tp_slots_raises(self, connected_client, patched_orders):
        extra = {"price": 20100.0, "quantity": 1, "level": "x", "target_index": 2}
        with pytest.raises(ValueError, match="exactly 2 TP"):
            await connected_client.place_bracket_order(
                ticker="MNQ",
                direction="long",
                quantity=3,
                entry_type="market",
                stop_price=19990.0,
                tp_slots=(*_tp_slots(), extra),
                oca_group=_TEST_OCA,
            )

    @pytest.mark.asyncio
    async def test_missing_stop_raises(self, connected_client, patched_orders):
        with pytest.raises(ValueError, match="stop_price"):
            await connected_client.place_bracket_order(
                ticker="MNQ",
                direction="long",
                quantity=2,
                entry_type="market",
                stop_price=0.0,
                tp_slots=_tp_slots(),
                oca_group=_TEST_OCA,
            )

    @pytest.mark.asyncio
    async def test_limit_entry_without_limit_price_raises(self, connected_client, patched_orders):
        with pytest.raises(ValueError, match="entry_limit_price"):
            await connected_client.place_bracket_order(
                ticker="MNQ",
                direction="long",
                quantity=2,
                entry_type="limit",
                stop_price=19990.0,
                tp_slots=_tp_slots(),
                entry_limit_price=None,
                oca_group=_TEST_OCA,
            )

    @pytest.mark.asyncio
    async def test_empty_oca_group_raises(self, connected_client, patched_orders):
        with pytest.raises(ValueError, match="oca_group"):
            await connected_client.place_bracket_order(
                ticker="MNQ",
                direction="long",
                quantity=2,
                entry_type="market",
                stop_price=19990.0,
                tp_slots=_tp_slots(),
                oca_group="",
            )


# =============================================================================
# Not-connected / no-contract / placement failure
# =============================================================================


class TestPlaceBracketOrderFailurePaths:
    @pytest.mark.asyncio
    async def test_not_connected_returns_failure(self, client, patched_orders):
        client._connected = False

        result = await client.place_bracket_order(
            ticker="MNQ",
            direction="long",
            quantity=2,
            entry_type="market",
            stop_price=19990.0,
            tp_slots=_tp_slots(),
            oca_group=_TEST_OCA,
        )

        assert result["ok"] is False
        assert result["error"] == "not_connected"

    @pytest.mark.asyncio
    async def test_no_qualified_contract_returns_failure(self, client, patched_orders):
        client._connected = True

        result = await client.place_bracket_order(
            ticker="MNQ",
            direction="long",
            quantity=2,
            entry_type="market",
            stop_price=19990.0,
            tp_slots=_tp_slots(),
            oca_group=_TEST_OCA,
        )

        assert result["ok"] is False
        assert result["error"] == "no_contract"

    @pytest.mark.asyncio
    async def test_placement_failure_mid_submission_cancels_placed_orders(
        self, connected_client, mock_ib, patched_orders
    ):
        """If placeOrder raises on the 3rd call, the 2 placed orders must be cancelled."""
        call_count = {"n": 0}

        def _place(_contract, order):
            call_count["n"] += 1
            if call_count["n"] == 3:
                raise Exception("Connection dropped mid-bracket")
            return make_ib_trade(order_id=int(order.orderId))

        mock_ib.placeOrder.side_effect = _place

        result = await connected_client.place_bracket_order(
            ticker="MNQ",
            direction="long",
            quantity=2,
            entry_type="market",
            stop_price=19990.0,
            tp_slots=_tp_slots(),
            oca_group=_TEST_OCA,
        )

        assert result["ok"] is False
        assert "placement_error" in (result["error"] or "")
        assert mock_ib.cancelOrder.call_count == 2, (
            "both successfully-placed orders must be cancelled on partial failure"
        )

    @pytest.mark.asyncio
    async def test_placement_failure_on_first_order_no_cancels(
        self, connected_client, mock_ib, patched_orders
    ):
        mock_ib.placeOrder.side_effect = Exception("Instant rejection")

        result = await connected_client.place_bracket_order(
            ticker="MNQ",
            direction="long",
            quantity=2,
            entry_type="market",
            stop_price=19990.0,
            tp_slots=_tp_slots(),
            oca_group=_TEST_OCA,
        )

        assert result["ok"] is False
        assert mock_ib.cancelOrder.call_count == 0
