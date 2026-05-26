"""Unit tests for IBKREventService._store_order_event().

Covers the IBTrade → ibkr_orders upsert path: the projection of
ib_async fields onto the repository input, the ibkr_perm_id=0 skip rule, and
trade_id resolution via the existing entry/stop/exit_order_ids lookup.
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from services.ibkr_event_service import IBKREventService


@pytest.fixture
def mock_db():
    return MagicMock()


@pytest.fixture
def service(mock_db):
    svc = IBKREventService(mock_db)
    # Replace repos with mocks so we can assert calls without hitting a DB.
    svc._orders_repo = MagicMock()
    svc._orders_repo.upsert = AsyncMock(return_value=uuid4())
    svc._trade_repo = MagicMock()
    svc._trade_repo.find_by_order_id = AsyncMock(return_value=None)
    return svc


def _make_ib_trade(
    *,
    ibkr_perm_id: int,
    order_id: int,
    action: str = "BUY",
    order_type: str = "LMT",
    quantity: float = 1.0,
    lmt_price: float | None = 6000.0,
    aux_price: float | None = None,
    tif: str = "DAY",
    oca_group: str | None = None,
    oca_type: int = 0,
    parent_id: int = 0,
    transmit: bool = True,
    outside_rth: bool = False,
    client_id: int | None = 1,
    status: str = "Submitted",
    filled: float = 0.0,
    remaining: float = 1.0,
    avg_fill_price: float = 0.0,
    symbol: str = "MES",
    local_symbol: str = "MESM6",
    log_times: list[datetime] | None = None,
    fills: list[tuple[float, float, datetime]] | None = None,
):
    """Build a SimpleNamespace mimicking ib_async's Trade(order, contract, orderStatus, log, fills).

    ``fills`` is a list of ``(shares, price, time)`` tuples populating
    ``trade.fills[].execution`` for sync-pulled order tests.
    """
    order = SimpleNamespace(
        permId=ibkr_perm_id,
        orderId=order_id,
        action=action,
        orderType=order_type,
        totalQuantity=quantity,
        lmtPrice=lmt_price if lmt_price is not None else 0.0,
        auxPrice=aux_price if aux_price is not None else 0.0,
        tif=tif,
        ocaGroup=oca_group or "",
        ocaType=oca_type,
        parentId=parent_id,
        transmit=transmit,
        outsideRth=outside_rth,
        clientId=client_id,
    )
    contract = SimpleNamespace(symbol=symbol, localSymbol=local_symbol)
    order_status = SimpleNamespace(
        status=status,
        filled=filled,
        remaining=remaining,
        avgFillPrice=avg_fill_price,
    )
    log = [SimpleNamespace(time=t) for t in (log_times or [])]
    fill_objs = [
        SimpleNamespace(execution=SimpleNamespace(shares=s, price=p, time=t))
        for s, p, t in (fills or [])
    ]
    return SimpleNamespace(
        order=order, contract=contract, orderStatus=order_status, log=log, fills=fill_objs
    )


class TestStoreOrderEvent:
    @pytest.mark.asyncio
    async def test_skips_untransmitted_order(self, service):
        """ibkr_perm_id == 0 means the order hasn't been transmitted to IBKR yet — skip."""
        ib_trade = _make_ib_trade(ibkr_perm_id=0, order_id=42)

        await service._store_order_event(ib_trade)

        service._orders_repo.upsert.assert_not_called()

    @pytest.mark.asyncio
    async def test_upserts_minimal_lmt_order(self, service):
        """Live LMT order projects all required fields onto the upsert payload."""
        t0 = datetime(2026, 5, 5, 10, 0, tzinfo=timezone.utc)
        t1 = datetime(2026, 5, 5, 10, 0, 5, tzinfo=timezone.utc)
        ib_trade = _make_ib_trade(
            ibkr_perm_id=12345,
            order_id=42,
            action="BUY",
            order_type="LMT",
            quantity=2.0,
            lmt_price=6000.5,
            tif="DAY",
            status="Submitted",
            filled=0.0,
            remaining=2.0,
            log_times=[t0, t1],
        )

        await service._store_order_event(ib_trade)

        service._orders_repo.upsert.assert_awaited_once()
        data = service._orders_repo.upsert.await_args[0][0]
        assert data["ibkr_perm_id"] == 12345
        assert data["ibkr_order_id"] == 42
        assert data["action"] == "BUY"
        assert data["order_type"] == "LMT"
        assert data["quantity"] == 2.0
        assert data["limit_price"] == 6000.5
        assert data["aux_price"] is None
        assert data["tif"] == "DAY"
        assert data["status"] == "Submitted"
        assert data["filled_qty"] == 0.0
        assert data["remaining_qty"] == 2.0
        assert data["avg_fill_price"] is None  # 0.0 is coerced to None
        assert data["submitted_at"] == t0
        assert data["last_status_at"] == t1
        assert data["ticker"] == "MES"
        assert data["contract_ticker"] == "MESM6"

    @pytest.mark.asyncio
    async def test_resolves_trade_id_from_order_id(self, service):
        """When find_by_order_id returns a trade, trade_id is set on the payload."""
        trade_id = uuid4()
        service._trade_repo.find_by_order_id = AsyncMock(
            return_value={"id": trade_id, "status": "open"}
        )
        ib_trade = _make_ib_trade(
            ibkr_perm_id=999,
            order_id=42,
            log_times=[datetime(2026, 5, 5, 10, 0, tzinfo=timezone.utc)],
        )

        await service._store_order_event(ib_trade)

        data = service._orders_repo.upsert.await_args[0][0]
        assert data["keryx_trade_id"] == trade_id

    @pytest.mark.asyncio
    async def test_unresolved_trade_id_is_none(self, service):
        """No matching trade → trade_id stays None (link_orphans backfills later)."""
        service._trade_repo.find_by_order_id = AsyncMock(return_value=None)
        ib_trade = _make_ib_trade(
            ibkr_perm_id=999,
            order_id=42,
            log_times=[datetime(2026, 5, 5, 10, 0, tzinfo=timezone.utc)],
        )

        await service._store_order_event(ib_trade)

        data = service._orders_repo.upsert.await_args[0][0]
        assert data["keryx_trade_id"] is None

    @pytest.mark.asyncio
    async def test_filled_status_carries_avg_fill_price(self, service):
        """Filled orders pass avg_fill_price through (non-zero, non-nan)."""
        ib_trade = _make_ib_trade(
            ibkr_perm_id=2001,
            order_id=300,
            status="Filled",
            filled=1.0,
            remaining=0.0,
            avg_fill_price=6005.25,
            log_times=[datetime(2026, 5, 5, 10, 0, tzinfo=timezone.utc)],
        )

        await service._store_order_event(ib_trade)

        data = service._orders_repo.upsert.await_args[0][0]
        assert data["status"] == "Filled"
        assert data["filled_qty"] == 1.0
        assert data["remaining_qty"] == 0.0
        assert data["avg_fill_price"] == 6005.25

    @pytest.mark.asyncio
    async def test_sync_pulled_filled_order_derives_from_fills(self, service):
        """Sync-pulled orders (reqCompletedOrders/reqAllOpenOrders) arrive with
        empty orderStatus.filled/avgFillPrice and totalQuantity=0; execution
        detail lives on trade.fills[]. Without the fallback, the Orders modal
        renders 'Qty 0, Avg Fill —' for filled orders Keryx didn't capture
        via live status events (the user's 2026-05-06 manual close).
        """
        fill_t0 = datetime(2026, 5, 6, 14, 17, 30, tzinfo=timezone.utc)
        fill_t1 = datetime(2026, 5, 6, 14, 17, 31, tzinfo=timezone.utc)
        ib_trade = _make_ib_trade(
            ibkr_perm_id=7001,
            order_id=800,
            action="BUY",
            order_type="MKT",
            quantity=0.0,
            lmt_price=None,
            status="Filled",
            filled=0.0,
            remaining=0.0,
            avg_fill_price=0.0,
            log_times=[],
            fills=[(1.0, 28430.0, fill_t1), (1.0, 28431.0, fill_t0)],
        )

        await service._store_order_event(ib_trade)

        data = service._orders_repo.upsert.await_args[0][0]
        assert data["status"] == "Filled"
        assert data["quantity"] == 2.0
        assert data["filled_qty"] == 2.0
        assert data["avg_fill_price"] == pytest.approx(28430.5)
        assert data["submitted_at"] == fill_t0  # earliest fill time, not now()

    @pytest.mark.asyncio
    async def test_sync_pulled_order_recovers_order_id_and_client_id_from_fills(self, service):
        """reqCompletedOrders returns order.orderId=0/clientId=0 for orders that
        finished in a prior session, but each Fill carries the real values on
        execution.orderId/clientId. Without this fallback, the row is stored
        with order_id=0 (no executions can join to it for Comm./P&L) and
        client_id=0 (rendered as 'Manual' in the dialog).
        """
        fill_t = datetime(2026, 5, 6, 14, 17, 30, tzinfo=timezone.utc)
        ib_trade = _make_ib_trade(
            ibkr_perm_id=7003,
            order_id=0,
            client_id=0,
            quantity=0.0,
            status="Filled",
            filled=0.0,
            remaining=0.0,
            avg_fill_price=0.0,
            log_times=[],
            fills=[(2.0, 28430.0, fill_t)],
        )
        ib_trade.fills[0].execution.orderId = 84
        ib_trade.fills[0].execution.clientId = 1

        await service._store_order_event(ib_trade)

        data = service._orders_repo.upsert.await_args[0][0]
        assert data["ibkr_order_id"] == 84
        assert data["client_id"] == 1

    @pytest.mark.asyncio
    async def test_price_only_modification_persists_to_mirror(self, service):
        """T3.1 (Bug 13.2 / C1): a price-only modify (aux 5990 → 5985 on a
        SL, status/filled/remaining unchanged) must invalidate the cache
        and reach the upsert path.

        Today's bug: the cache key was ``(status, filled, remaining)``, so
        an aux-only change at IBKR (operator edits SL via the IBKR mobile
        app, or BC issues a modify the broker accepts price-side only)
        looked identical to the cached state and ``_store_order_event``
        early-returned — never persisting to ``ibkr_orders`` and
        never running the B2 pending-clear check.

        Fix: aux_price and limit_price participate in the cache key.
        """
        # Pre-warm the cache as if we had just stored a Submitted SL with
        # aux 5990.
        ib_trade_initial = _make_ib_trade(
            ibkr_perm_id=8001,
            order_id=900,
            action="SELL",
            order_type="STP",
            quantity=1.0,
            lmt_price=None,
            aux_price=5990.0,
            status="Submitted",
            filled=0.0,
            remaining=1.0,
            log_times=[datetime(2026, 5, 14, 9, 30, tzinfo=timezone.utc)],
        )
        await service._store_order_event(ib_trade_initial)
        assert service._orders_repo.upsert.await_count == 1

        # Operator edits SL via IBKR mobile: aux 5990 → 5985. status/
        # filled/remaining are identical to the cached row.
        ib_trade_modified = _make_ib_trade(
            ibkr_perm_id=8001,
            order_id=900,
            action="SELL",
            order_type="STP",
            quantity=1.0,
            lmt_price=None,
            aux_price=5985.0,
            status="Submitted",
            filled=0.0,
            remaining=1.0,
            log_times=[datetime(2026, 5, 14, 9, 31, tzinfo=timezone.utc)],
        )

        await service._store_order_event(ib_trade_modified)

        # Today (cache key on status/filled/remaining only): upsert count
        # stays at 1 — the modification is invisible to the mirror table.
        # After C1: upsert fires again, persisting the new aux_price.
        assert service._orders_repo.upsert.await_count == 2, (
            "price-only modification must invalidate the cache so the mirror "
            "table reflects the new aux_price (Bug 13.2 / C1)"
        )
        last_data = service._orders_repo.upsert.await_args[0][0]
        assert last_data["aux_price"] == 5985.0

    @pytest.mark.asyncio
    async def test_sync_pulled_filled_order_debounces_on_repeated_poll(self, service):
        """A second sync_orders call returning the same IBTrade must hit the
        debounce cache, not re-derive + re-upsert.

        Regression guard: cache keying on raw orderStatus.filled (always 0 for
        sync) while storing the derived value (e.g. 2.0) would cause every
        sync poll to look like a state change.
        """
        fill_t = datetime(2026, 5, 6, 14, 17, 30, tzinfo=timezone.utc)
        ib_trade = _make_ib_trade(
            ibkr_perm_id=7002,
            order_id=801,
            quantity=0.0,
            status="Filled",
            filled=0.0,
            remaining=0.0,
            avg_fill_price=0.0,
            log_times=[],
            fills=[(2.0, 28430.0, fill_t)],
        )

        await service._store_order_event(ib_trade)
        await service._store_order_event(ib_trade)

        assert service._orders_repo.upsert.await_count == 1

    @pytest.mark.asyncio
    async def test_sync_pulled_filled_order_prefers_log_submitted_at(self, service):
        """When the sync result still carries a log entry (rare but possible),
        log[0].time wins over the fills-derived earliest execution time.
        Live event parity: log_entries always seeds submitted_at.
        """
        log_t = datetime(2026, 5, 6, 14, 17, 0, tzinfo=timezone.utc)
        fill_t = datetime(2026, 5, 6, 14, 17, 30, tzinfo=timezone.utc)
        ib_trade = _make_ib_trade(
            ibkr_perm_id=7003,
            order_id=802,
            quantity=0.0,
            status="Filled",
            filled=0.0,
            remaining=0.0,
            log_times=[log_t],
            fills=[(2.0, 28430.0, fill_t)],
        )

        await service._store_order_event(ib_trade)

        data = service._orders_repo.upsert.await_args[0][0]
        assert data["submitted_at"] == log_t
        assert data["filled_qty"] == 2.0  # fills still derive qty

    @pytest.mark.asyncio
    async def test_live_filled_event_does_not_use_fills_fallback(self, service):
        """Live orderStatus events have populated filled/avgFillPrice; the
        fills[] fallback must NOT trigger and override them. (Trigger condition
        is filled_qty == 0; this guards against accidental scope creep.)
        """
        ib_trade = _make_ib_trade(
            ibkr_perm_id=7004,
            order_id=803,
            quantity=2.0,
            status="Filled",
            filled=2.0,
            remaining=0.0,
            avg_fill_price=28000.0,
            log_times=[datetime(2026, 5, 6, 14, 17, 0, tzinfo=timezone.utc)],
            fills=[(99.0, 99999.0, datetime(2026, 1, 1, tzinfo=timezone.utc))],
        )

        await service._store_order_event(ib_trade)

        data = service._orders_repo.upsert.await_args[0][0]
        assert data["quantity"] == 2.0
        assert data["filled_qty"] == 2.0
        assert data["avg_fill_price"] == 28000.0

    @pytest.mark.asyncio
    async def test_stop_order_projects_aux_price_and_parent(self, service):
        """STP order projects aux_price + ibkr_parent_order_id on the payload.

        Post-migration 145: the OCA columns were dropped — native brackets
        enforce the "exactly one exit fills" invariant via IBKR's bracket
        primitive (parent + SL + TP children), not via OCA groups. The
        parent_order_id rename to ibkr_parent_order_id is part of the same
        prefix pass that renamed perm_id/order_id/trade_id.
        """
        ib_trade = _make_ib_trade(
            ibkr_perm_id=3001,
            order_id=400,
            action="SELL",
            order_type="STP",
            lmt_price=None,
            aux_price=5950.0,
            parent_id=399,
            log_times=[datetime(2026, 5, 5, 10, 0, tzinfo=timezone.utc)],
        )

        await service._store_order_event(ib_trade)

        data = service._orders_repo.upsert.await_args[0][0]
        assert data["order_type"] == "STP"
        assert data["limit_price"] is None  # 0.0 coerced
        assert data["aux_price"] == 5950.0
        assert data["ibkr_parent_order_id"] == 399
        # OCA columns are no longer projected onto the payload.
        assert "oca_group" not in data
        assert "oca_type" not in data

    @pytest.mark.asyncio
    async def test_upsert_failure_does_not_raise(self, service):
        """Persistence error must not crash the openOrderEvent/orderStatusEvent callback."""
        service._orders_repo.upsert = AsyncMock(side_effect=Exception("DB down"))
        ib_trade = _make_ib_trade(
            ibkr_perm_id=4001,
            order_id=500,
            log_times=[datetime(2026, 5, 5, 10, 0, tzinfo=timezone.utc)],
        )

        await service._store_order_event(ib_trade)  # must not raise

    @pytest.mark.asyncio
    async def test_no_log_entries_falls_back_to_now(self, service):
        """Trades with empty log fall back to now() for both timestamps."""
        ib_trade = _make_ib_trade(ibkr_perm_id=5001, order_id=600, log_times=[])

        await service._store_order_event(ib_trade)

        data = service._orders_repo.upsert.await_args[0][0]
        assert isinstance(data["submitted_at"], datetime)
        assert isinstance(data["last_status_at"], datetime)
        assert data["submitted_at"].tzinfo == timezone.utc

    @pytest.mark.asyncio
    async def test_debounces_repeated_event_same_state(self, service):
        """ib_async fires open+status events for the same transition; the second
        identical (status, filled, remaining) tuple must short-circuit before
        find_by_order_id and the UPSERT — for orders already linked to a
        Keryx trade.

        The fixture's default ``find_by_order_id`` returns None, which
        triggers the 2026-05-26 race-window backfill path (re-resolve on
        duplicate events to backfill ``ibkr_orders.keryx_trade_id`` once
        ``submit_bracket`` binds the orderId). To pin the fast-path
        debounce we override the resolver to return a trade, matching
        the happy-path post-bind state.
        """
        from uuid import uuid4

        service._trade_repo.find_by_order_id = AsyncMock(return_value={"id": uuid4()})

        log_times = [datetime(2026, 5, 5, 10, 0, tzinfo=timezone.utc)]
        ib_trade = _make_ib_trade(ibkr_perm_id=6001, order_id=700, log_times=log_times)

        await service._store_order_event(ib_trade)
        await service._store_order_event(ib_trade)

        assert service._orders_repo.upsert.await_count == 1
        # find_by_order_id only called on the first event.
        assert service._trade_repo.find_by_order_id.await_count == 1

    @pytest.mark.asyncio
    async def test_unlinked_order_retries_resolution_on_duplicate_event(self, service):
        """Race-window backfill: when ``find_by_order_id`` returns None on
        first sight (the order's ``keryx_orders.ibkr_order_id`` hasn't
        been bound yet by ``submit_bracket``), a subsequent identical
        event MUST re-attempt resolution rather than short-circuiting
        with the stale None — otherwise ``ibkr_orders.keryx_trade_id``
        stays NULL forever for orders that don't change state again,
        and the keryx_trades → ibkr_orders ON DELETE CASCADE breaks.

        Pinned for the 2026-05-26 orphan-trade incident.

        Upsert still only fires once (no progress to write — both
        events resolved to None and state is identical); only the
        resolver re-runs.
        """
        log_times = [datetime(2026, 5, 5, 10, 0, tzinfo=timezone.utc)]
        ib_trade = _make_ib_trade(ibkr_perm_id=6003, order_id=702, log_times=log_times)

        await service._store_order_event(ib_trade)
        await service._store_order_event(ib_trade)

        # Resolver re-runs so the bind, if it just landed, can backfill.
        assert service._trade_repo.find_by_order_id.await_count == 2
        # But the upsert still debounces — same state + still-None
        # trade_id means there's nothing new to write.
        assert service._orders_repo.upsert.await_count == 1

    @pytest.mark.asyncio
    async def test_status_change_breaks_debounce(self, service):
        """A status change must invalidate the cache and trigger another upsert."""
        log_times = [datetime(2026, 5, 5, 10, 0, tzinfo=timezone.utc)]
        first = _make_ib_trade(
            ibkr_perm_id=6002, order_id=701, status="Submitted", log_times=log_times
        )
        second = _make_ib_trade(
            ibkr_perm_id=6002,
            order_id=701,
            status="Filled",
            filled=1.0,
            remaining=0.0,
            avg_fill_price=6005.0,
            log_times=log_times,
        )

        await service._store_order_event(first)
        await service._store_order_event(second)

        assert service._orders_repo.upsert.await_count == 2

    @pytest.mark.asyncio
    async def test_cached_trade_id_avoids_resolve_lookup(self, service):
        """Once trade_id is resolved for a ibkr_perm_id, subsequent events should
        reuse it without another find_by_order_id call."""
        trade_id = uuid4()
        service._trade_repo.find_by_order_id = AsyncMock(
            return_value={"id": trade_id, "status": "open"}
        )
        log_times = [datetime(2026, 5, 5, 10, 0, tzinfo=timezone.utc)]
        first = _make_ib_trade(
            ibkr_perm_id=6003, order_id=702, status="Submitted", log_times=log_times
        )
        second = _make_ib_trade(
            ibkr_perm_id=6003,
            order_id=702,
            status="Filled",
            filled=1.0,
            remaining=0.0,
            avg_fill_price=6010.0,
            log_times=log_times,
        )

        await service._store_order_event(first)
        await service._store_order_event(second)

        assert service._trade_repo.find_by_order_id.await_count == 1
        # Both upserts carry the cached trade_id. Post-migration 145 renamed
        # the IBKR-side FK column to keryx_trade_id to match its semantics.
        for call in service._orders_repo.upsert.await_args_list:
            assert call[0][0]["keryx_trade_id"] == trade_id

    @pytest.mark.asyncio
    async def test_keryx_client_id_captured(self, service):
        """Keryx-issued orders carry clientId=1 from the IBKR connection."""
        ib_trade = _make_ib_trade(
            ibkr_perm_id=8001,
            order_id=900,
            client_id=1,
            log_times=[datetime(2026, 5, 5, 10, 0, tzinfo=timezone.utc)],
        )

        await service._store_order_event(ib_trade)

        data = service._orders_repo.upsert.await_args[0][0]
        assert data["client_id"] == 1

    @pytest.mark.asyncio
    async def test_manual_client_id_captured(self, service):
        """Manual orders from IBKR Mobile / TWS arrive with clientId=0."""
        ib_trade = _make_ib_trade(
            ibkr_perm_id=8002,
            order_id=901,
            client_id=0,
            log_times=[datetime(2026, 5, 5, 10, 0, tzinfo=timezone.utc)],
        )

        await service._store_order_event(ib_trade)

        data = service._orders_repo.upsert.await_args[0][0]
        assert data["client_id"] == 0

    @pytest.mark.asyncio
    async def test_missing_client_id_is_none(self, service):
        """If clientId attribute is absent (older ib_async events), store NULL."""
        ib_trade = _make_ib_trade(
            ibkr_perm_id=8003,
            order_id=902,
            client_id=None,
            log_times=[datetime(2026, 5, 5, 10, 0, tzinfo=timezone.utc)],
        )

        await service._store_order_event(ib_trade)

        data = service._orders_repo.upsert.await_args[0][0]
        assert data["client_id"] is None


class TestSyncOrders:
    @pytest.mark.asyncio
    async def test_sync_orders_no_client_returns_zero(self, service, monkeypatch):
        """No connected IBKR client → sync_orders returns 0 without raising."""
        import main as _main

        monkeypatch.setattr(_main, "ibkr_client", None, raising=False)

        count = await service.sync_orders()

        assert count == 0
        service._orders_repo.upsert.assert_not_called()

    @pytest.mark.asyncio
    async def test_sync_orders_disconnected_client_returns_zero(self, service, monkeypatch):
        """Disconnected client → sync_orders returns 0."""
        import main as _main

        fake = MagicMock()
        fake.is_connected = MagicMock(return_value=False)
        monkeypatch.setattr(_main, "ibkr_client", fake, raising=False)

        count = await service.sync_orders()

        assert count == 0

    @pytest.mark.asyncio
    async def test_sync_orders_upserts_each_ib_trade(self, service, monkeypatch):
        """Each IBTrade returned by get_all_trades flows through _store_order_event."""
        import main as _main

        ib_trades = [
            _make_ib_trade(
                ibkr_perm_id=100 + i,
                order_id=10 + i,
                log_times=[datetime(2026, 5, 5, 10, 0, tzinfo=timezone.utc)],
            )
            for i in range(3)
        ]
        fake = MagicMock()
        fake.is_connected = MagicMock(return_value=True)
        fake.get_all_trades = AsyncMock(return_value=ib_trades)
        monkeypatch.setattr(_main, "ibkr_client", fake, raising=False)

        count = await service.sync_orders()

        assert count == 3
        assert service._orders_repo.upsert.await_count == 3

    @pytest.mark.asyncio
    async def test_sync_orders_skips_untransmitted_without_raising(self, service, monkeypatch):
        """ibkr_perm_id=0 rows are silently skipped; rest of the batch still upserts."""
        import main as _main

        ib_trades = [
            _make_ib_trade(
                ibkr_perm_id=200,
                order_id=20,
                log_times=[datetime(2026, 5, 5, 10, 0, tzinfo=timezone.utc)],
            ),
            _make_ib_trade(ibkr_perm_id=0, order_id=21),  # skipped (ibkr_perm_id=0, no upsert)
            _make_ib_trade(
                ibkr_perm_id=202,
                order_id=22,
                log_times=[datetime(2026, 5, 5, 10, 0, tzinfo=timezone.utc)],
            ),
        ]
        fake = MagicMock()
        fake.is_connected = MagicMock(return_value=True)
        fake.get_all_trades = AsyncMock(return_value=ib_trades)
        monkeypatch.setattr(_main, "ibkr_client", fake, raising=False)

        count = await service.sync_orders()

        # Only the two with non-zero ibkr_perm_id reach the upsert path.
        assert service._orders_repo.upsert.await_count == 2
        # All three are "processed" — the skip is a graceful early return.
        assert count == 3
