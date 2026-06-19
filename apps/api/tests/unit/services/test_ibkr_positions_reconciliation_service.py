"""
Unit tests for IBKRPositionsReconciliationService.

Covers each of the four check types plus de-dup/ack/re-alert cadence logic.
IBKRClient and TradeRepository are mocked at the boundary.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
import pytz

from domain.types import BrokerOpenOrderDict, BrokerPositionDict
from services.ibkr_positions_reconciliation_service import (
    IBKRPositionsReconciliationService,
    ReconciliationIssue,
)

# =============================================================================
# Fixtures
# =============================================================================


def make_trade(
    *,
    trade_id=None,
    ticker="MNQ",
    contract_ticker="MNQM6",
    direction="long",
    status="open",
    quantity=2,
    remaining_quantity=None,
    ibkr_entry_order_id=None,
    ibkr_stop_order_id=None,
    ibkr_tp_order_ids=None,
    backtest_run_id=None,
    opened_at=None,
):
    """Build a trade dict with the post-migration 145 shape.

    Dropped fields: bracket_state, quantity (collapsed into initial_quantity),
    exit_order_ids[] (Keryx-issued exit orders now live on keryx_orders
    with order_role='exit'). Tests that previously stamped these onto the
    dict simply omit them.
    """
    return {
        "id": trade_id or uuid4(),
        "ticker": ticker,
        "contract_ticker": contract_ticker,
        "direction": direction,
        "status": status,
        "initial_quantity": quantity,
        "remaining_quantity": remaining_quantity if remaining_quantity is not None else quantity,
        "ibkr_entry_order_id": ibkr_entry_order_id,
        "ibkr_stop_order_id": ibkr_stop_order_id,
        "ibkr_tp_order_ids": ibkr_tp_order_ids or {},
        "backtest_run_id": backtest_run_id,
        "opened_at": opened_at or datetime(2026, 5, 6, 14, 0, tzinfo=timezone.utc),
    }


@pytest.fixture
def mock_ibkr():
    ibkr = MagicMock()
    ibkr.is_connected = MagicMock(return_value=True)
    ibkr.get_positions = AsyncMock(return_value=[])
    ibkr.get_open_orders = AsyncMock(return_value=[])
    ibkr.get_order_status = AsyncMock(return_value=None)
    ibkr.cancel_order = AsyncMock(return_value=True)
    return ibkr


@pytest.fixture
def mock_trade_repo():
    repo = MagicMock()
    repo.get_active_trades = AsyncMock(return_value=[])

    # Reconciler reads per-bracket order IDs via keryx_brackets in the new
    # design. These tests historically stamp legacy fields directly on the
    # trade row (ibkr_stop_order_id, ibkr_tp_order_ids); synthesize bracket rows from
    # those legacy fields so the new code path sees the same picture without
    # forcing every test to construct bracket dicts explicitly.
    async def _synth_brackets(trade_id):
        active = await repo.get_active_trades.return_value if False else None  # noqa: F841
        # AsyncMock.return_value is the resolved list; iterate it to find the trade.
        trades = repo.get_active_trades.return_value or []
        target = next((t for t in trades if t.get("id") == trade_id), None)
        if target is None:
            return []
        # If the test set explicit brackets via repo.get_brackets_for_trade.return_value,
        # honor that. Otherwise synthesize from legacy fields.
        explicit = (
            repo.get_brackets_for_trade.return_value
            if not callable(getattr(repo.get_brackets_for_trade, "side_effect", None))
            else None
        )
        if explicit:
            return explicit
        entry_oid = target.get("ibkr_entry_order_id")
        stop_oid = target.get("ibkr_stop_order_id")
        tp_oids_raw = target.get("ibkr_tp_order_ids") or {}
        # Some legacy tests stash this as a JSON string (asyncpg JSONB pattern).
        # Decode here so the bracket synthesis doesn't blow up on non-dict input.
        if isinstance(tp_oids_raw, str):
            import json as _json

            try:
                tp_oids_dict = _json.loads(tp_oids_raw) or {}
            except ValueError:
                tp_oids_dict = {}
        else:
            tp_oids_dict = tp_oids_raw
        if not stop_oid and not tp_oids_dict and not entry_oid:
            return []
        # One bracket per TP slot, all sharing the trade's stop. If only stop
        # or entry exists (no TPs), emit a single TP-less bracket so the
        # _collect_known_order_ids walker still sees the entry/stop OIDs.
        if tp_oids_dict:
            return [
                {
                    "id": uuid4(),
                    "trade_id": trade_id,
                    "tp_rank": int(meta.get("tp_rank", i)),
                    "quantity": int(meta.get("quantity", 1)),
                    "ibkr_entry_order_id": target.get("ibkr_entry_order_id"),
                    "ibkr_stop_order_id": stop_oid,
                    "ibkr_tp_order_id": tp_oid,
                }
                for i, (tp_oid, meta) in enumerate(tp_oids_dict.items())
            ]
        return [
            {
                "id": uuid4(),
                "trade_id": trade_id,
                "tp_rank": 0,
                "quantity": int(target.get("quantity") or 1),
                "ibkr_entry_order_id": target.get("ibkr_entry_order_id"),
                "ibkr_stop_order_id": stop_oid,
                "ibkr_tp_order_id": None,
            }
        ]

    repo.get_brackets_for_trade = AsyncMock(side_effect=_synth_brackets)

    # The reconciler now batch-fetches brackets via get_brackets_for_trades
    # (plural). Wire it as a delegating wrapper around the per-trade
    # synthesizer so existing tests don't have to change shape.
    async def _synth_brackets_batch(trade_ids):
        return {tid: await _synth_brackets(tid) for tid in trade_ids}

    repo.get_brackets_for_trades = AsyncMock(side_effect=_synth_brackets_batch)

    # Race-stuck recovery branch reads sum(trade_exits.quantity); default 0
    # so the reconciler falls through to the existing fills-based path
    # unless a test sets it explicitly.
    repo.sum_exit_quantities = AsyncMock(return_value=0)

    # Phantom-pending check: run_once calls these on every pass when a
    # trade_service is wired. Default to "no stuck pending trades" / a
    # successful cancel so existing run_once tests are unaffected.
    repo.get_pending_trades_older_than = AsyncMock(return_value=[])
    repo.cancel_trade = AsyncMock(return_value="UPDATE 1")
    return repo


@pytest.fixture
def service(mock_ibkr, mock_trade_repo):
    return IBKRPositionsReconciliationService(mock_ibkr, mock_trade_repo)


# =============================================================================
# Check: position mismatch
# =============================================================================


class TestPositionMismatch:
    @pytest.mark.asyncio
    async def test_flags_when_ibkr_has_position_keryx_does_not(
        self, service, mock_ibkr, mock_trade_repo
    ):
        """Most important case: phantom position appears in IBKR."""
        mock_trade_repo.get_active_trades.return_value = []
        mock_ibkr.get_positions.return_value = [
            BrokerPositionDict(ticker="MNQ", quantity=-2, avg_cost=27100, unrealized_pnl=0)
        ]

        issues = await service.run_once()
        mismatches = [i for i in issues if i.kind == "position_mismatch"]

        assert len(mismatches) == 1
        assert "MNQ" in mismatches[0].summary
        assert "+0" in mismatches[0].summary  # Keryx=0
        assert "-2" in mismatches[0].summary  # IBKR=-2

    @pytest.mark.asyncio
    async def test_flags_when_keryx_has_position_ibkr_does_not(
        self, service, mock_ibkr, mock_trade_repo
    ):
        mock_trade_repo.get_active_trades.return_value = [
            make_trade(ticker="MNQ", direction="long", quantity=2)
        ]
        mock_ibkr.get_positions.return_value = []

        issues = await service.run_once()
        mismatches = [i for i in issues if i.kind == "position_mismatch"]

        assert len(mismatches) == 1
        assert mismatches[0].signature == "position_mismatch:MNQ"

    @pytest.mark.asyncio
    async def test_no_issue_when_positions_match(self, service, mock_ibkr, mock_trade_repo):
        mock_trade_repo.get_active_trades.return_value = [
            make_trade(ticker="MNQ", direction="long", quantity=2)
        ]
        mock_ibkr.get_positions.return_value = [
            BrokerPositionDict(ticker="MNQ", quantity=2, avg_cost=27100, unrealized_pnl=0)
        ]

        issues = await service.run_once()
        assert [i for i in issues if i.kind == "position_mismatch"] == []

    @pytest.mark.asyncio
    async def test_short_direction_sign_awareness(self, service, mock_ibkr, mock_trade_repo):
        """Short Keryx trade should sum as negative qty."""
        mock_trade_repo.get_active_trades.return_value = [
            make_trade(ticker="MNQ", direction="short", quantity=2)
        ]
        mock_ibkr.get_positions.return_value = [
            BrokerPositionDict(ticker="MNQ", quantity=-2, avg_cost=27100, unrealized_pnl=0)
        ]

        issues = await service.run_once()
        assert [i for i in issues if i.kind == "position_mismatch"] == []


# =============================================================================
# Check: ghost trade
# =============================================================================


class TestGhostTrade:
    @pytest.mark.asyncio
    async def test_flags_open_trade_with_no_ibkr_position(
        self, service, mock_ibkr, mock_trade_repo
    ):
        tid = uuid4()
        mock_trade_repo.get_active_trades.return_value = [make_trade(trade_id=tid, ticker="MNQ")]
        mock_ibkr.get_positions.return_value = []

        issues = await service.run_once()
        ghosts = [i for i in issues if i.kind == "ghost_trade"]

        assert len(ghosts) == 1
        assert ghosts[0].signature == f"ghost_trade:{str(tid)[:8]}"

    @pytest.mark.asyncio
    async def test_no_ghost_when_ibkr_has_matching_position(
        self, service, mock_ibkr, mock_trade_repo
    ):
        mock_trade_repo.get_active_trades.return_value = [
            make_trade(ticker="MNQ", direction="long")
        ]
        mock_ibkr.get_positions.return_value = [
            BrokerPositionDict(ticker="MNQ", quantity=2, avg_cost=27100, unrealized_pnl=0)
        ]

        issues = await service.run_once()
        assert [i for i in issues if i.kind == "ghost_trade"] == []


# =============================================================================
# Check: orphan order — THE Apr 24 regression test
# =============================================================================


class TestOrphanOrders:
    @pytest.mark.asyncio
    async def test_flags_live_order_not_in_any_open_trade(
        self, service, mock_ibkr, mock_trade_repo
    ):
        """Direct regression test for the Apr 24 orphan-TP leak scenario."""
        mock_trade_repo.get_active_trades.return_value = []
        mock_ibkr.get_open_orders.return_value = [
            BrokerOpenOrderDict(
                order_id=46,
                status="Submitted",
                action="SELL",
                quantity=2,
                ticker="MNQ",
                contract_ticker="MNQM6",
                order_type="LMT",
                limit_price=27366.0,
                aux_price=None,
            )
        ]

        issues = await service.run_once()
        orphans = [i for i in issues if i.kind == "orphan_order"]

        assert len(orphans) == 1
        assert orphans[0].signature == "orphan_order:46"
        assert "27366" in orphans[0].detail

    @pytest.mark.asyncio
    async def test_no_orphan_when_order_tracked_via_entry(
        self, service, mock_ibkr, mock_trade_repo
    ):
        mock_trade_repo.get_active_trades.return_value = [make_trade(ibkr_entry_order_id=44)]
        mock_ibkr.get_open_orders.return_value = [
            BrokerOpenOrderDict(
                order_id=44,
                status="Submitted",
                action="BUY",
                quantity=2,
                ticker="MNQ",
                contract_ticker="MNQM6",
                order_type="LMT",
                limit_price=None,
                aux_price=None,
            )
        ]

        issues = await service.run_once()
        assert [i for i in issues if i.kind == "orphan_order"] == []

    @pytest.mark.asyncio
    async def test_no_orphan_when_order_tracked_via_ibkr_tp_order_ids(
        self, service, mock_ibkr, mock_trade_repo
    ):
        mock_trade_repo.get_active_trades.return_value = [
            make_trade(
                ibkr_entry_order_id=44,
                ibkr_tp_order_ids={"46": {"level": "on_high", "quantity": 2}},
            )
        ]
        mock_ibkr.get_open_orders.return_value = [
            BrokerOpenOrderDict(
                order_id=46,
                status="Submitted",
                action="SELL",
                quantity=2,
                ticker="MNQ",
                contract_ticker="MNQM6",
                order_type="LMT",
                limit_price=27366.0,
                aux_price=None,
            )
        ]

        issues = await service.run_once()
        assert [i for i in issues if i.kind == "orphan_order"] == []

    @pytest.mark.asyncio
    async def test_ibkr_tp_order_ids_stored_as_json_string_also_matches(
        self, service, mock_ibkr, mock_trade_repo
    ):
        """asyncpg returns JSONB as strings unless a codec is registered."""
        mock_trade_repo.get_active_trades.return_value = [
            make_trade(
                ibkr_entry_order_id=44,
                ibkr_tp_order_ids='{"46": {"level": "on_high", "quantity": 2}}',
            )
        ]
        mock_ibkr.get_open_orders.return_value = [
            BrokerOpenOrderDict(
                order_id=46,
                status="Submitted",
                action="SELL",
                quantity=2,
                ticker="MNQ",
                contract_ticker="MNQM6",
                order_type="LMT",
                limit_price=27366.0,
                aux_price=None,
            )
        ]

        issues = await service.run_once()
        assert [i for i in issues if i.kind == "orphan_order"] == []

    @pytest.mark.asyncio
    async def test_manual_order_does_not_orphan_flag(self, service, mock_ibkr, mock_trade_repo):
        """Orders placed by the user via IBKR Mobile / TWS arrive with client_id=0.

        These should NOT be flagged as orphans even though they don't match
        any Keryx-tracked order_id — the user placed them deliberately, and
        flagging them generates noise instead of signal.
        """
        mock_trade_repo.get_active_trades.return_value = []
        mock_ibkr.get_open_orders.return_value = [
            BrokerOpenOrderDict(
                order_id=99,
                client_id=0,  # manual order
                status="Submitted",
                action="SELL",
                quantity=2,
                ticker="MNQ",
                contract_ticker="MNQM6",
                order_type="LMT",
                limit_price=27366.0,
                aux_price=None,
            )
        ]

        issues = await service.run_once()
        assert [i for i in issues if i.kind == "orphan_order"] == []

    @pytest.mark.asyncio
    async def test_keryx_order_with_explicit_client_id_still_flagged(
        self, service, mock_ibkr, mock_trade_repo
    ):
        """An untracked order with client_id=1 (Keryx-issued) is still an orphan."""
        mock_trade_repo.get_active_trades.return_value = []
        mock_ibkr.get_open_orders.return_value = [
            BrokerOpenOrderDict(
                order_id=99,
                client_id=1,
                status="Submitted",
                action="SELL",
                quantity=2,
                ticker="MNQ",
                contract_ticker="MNQM6",
                order_type="LMT",
                limit_price=27366.0,
                aux_price=None,
            )
        ]

        issues = await service.run_once()
        orphans = [i for i in issues if i.kind == "orphan_order"]
        assert len(orphans) == 1
        assert orphans[0].signature == "orphan_order:99"

    @pytest.mark.asyncio
    async def test_bracket_fill_no_orphans_or_stale_refs(self, service, mock_ibkr, mock_trade_repo):
        """Stop fires on a bracket → IBKR cancels TP1/TP2 server-side, trade closes.

        After the close, bracket-cancelled TP orderIds should NOT be flagged as
        orphans (their parent trade is no longer open) or stale refs (trade is
        closed). This sanity-checks that the poller is bracket-agnostic and
        doesn't generate spurious alerts after normal bracket-managed fills.
        """
        # Trade is already closed (status="closed") — get_active_trades
        # filters to status="open", so the closed bracket trade isn't returned
        # to the poller's open_trades list.
        mock_trade_repo.get_active_trades.return_value = []

        # IBKR's open_orders list won't include cancelled child orders either
        # (get_open_orders returns Submitted/PreSubmitted state). Simulate the
        # post-close state where the bracket children are gone.
        mock_ibkr.get_open_orders.return_value = []
        mock_ibkr.get_positions.return_value = []

        issues = await service.run_once()

        assert issues == [], (
            "Bracket-managed fills should not generate reconciliation issues; "
            "any flag here indicates the poller is mis-reading bracket state"
        )

    @pytest.mark.asyncio
    async def test_bracket_with_two_tp_children_all_match_no_orphans(
        self, service, mock_ibkr, mock_trade_repo
    ):
        """A live bracket trade with parent + stop + 2 TP children — all known orderIds.

        Verifies the poller correctly walks every bracket leg via the same
        known_oids set used today (ibkr_entry_order_id, ibkr_stop_order_id, ibkr_tp_order_ids).
        Confirms bracket-shape state is tracked end-to-end without changes to
        the poller.
        """
        mock_trade_repo.get_active_trades.return_value = [
            make_trade(
                ibkr_entry_order_id=100,
                ibkr_stop_order_id=101,
                ibkr_tp_order_ids={
                    "201": {"tp_rank": 0, "level": "tp1", "quantity": 1},
                    "202": {"tp_rank": 1, "level": "placeholder", "quantity": 1},
                },
            )
        ]
        mock_ibkr.get_open_orders.return_value = [
            BrokerOpenOrderDict(
                order_id=101,
                status="PreSubmitted",
                action="SELL",
                quantity=2,
                ticker="MNQ",
                contract_ticker="MNQM6",
                order_type="STP",
                limit_price=None,
                aux_price=19990.0,
            ),
            BrokerOpenOrderDict(
                order_id=201,
                status="PreSubmitted",
                action="SELL",
                quantity=1,
                ticker="MNQ",
                contract_ticker="MNQM6",
                order_type="LMT",
                limit_price=20030.0,
                aux_price=None,
            ),
            BrokerOpenOrderDict(
                order_id=202,
                status="PreSubmitted",
                action="SELL",
                quantity=1,
                ticker="MNQ",
                contract_ticker="MNQM6",
                order_type="LMT",
                limit_price=21500.0,  # placeholder at +1500 pts
                aux_price=None,
            ),
        ]
        mock_ibkr.get_positions.return_value = [
            BrokerPositionDict(ticker="MNQ", quantity=2, avg_cost=20000.0, unrealized_pnl=0.0)
        ]

        issues = await service.run_once()

        orphans = [i for i in issues if i.kind == "orphan_order"]
        stale = [i for i in issues if i.kind == "stale_ref"]
        assert orphans == [], f"Bracket children must not be flagged as orphans: {orphans}"
        assert stale == [], f"Live bracket children must not be flagged as stale: {stale}"

    @pytest.mark.asyncio
    async def test_pending_trade_entry_order_not_flagged_as_orphan(
        self, service, mock_ibkr, mock_trade_repo
    ):
        """Regression: pending Keryx trade has a working entry LMT (and held
        guard stop) at IBKR. Both order IDs must be in the known-orders set,
        otherwise the orphan check false-flags Keryx's own pre-fill orders.
        """
        mock_trade_repo.get_active_trades.return_value = [
            make_trade(status="awaiting_entry", ibkr_entry_order_id=44, ibkr_stop_order_id=45)
        ]
        mock_ibkr.get_open_orders.return_value = [
            BrokerOpenOrderDict(
                order_id=44,
                status="Submitted",
                action="SELL",
                quantity=2,
                ticker="MNQ",
                contract_ticker="MNQM6",
                order_type="LMT",
                limit_price=28445.0,
                aux_price=None,
            ),
            BrokerOpenOrderDict(
                order_id=45,
                status="PreSubmitted",
                action="BUY",
                quantity=2,
                ticker="MNQ",
                contract_ticker="MNQM6",
                order_type="STP",
                limit_price=None,
                aux_price=28495.0,
            ),
        ]

        issues = await service.run_once()
        assert [i for i in issues if i.kind == "orphan_order"] == []

    @pytest.mark.asyncio
    async def test_pending_trade_does_not_trigger_position_or_ghost(
        self, service, mock_ibkr, mock_trade_repo
    ):
        """A pending trade has no IBKR position yet (LMT working). Including
        it in the broader active-trades set must NOT cause position_mismatch
        or ghost_trade alerts — those checks must continue to operate only
        on status='open' rows.
        """
        mock_trade_repo.get_active_trades.return_value = [
            make_trade(
                status="awaiting_entry",
                ticker="MNQ",
                direction="short",
                quantity=2,
                ibkr_entry_order_id=44,
            )
        ]
        mock_ibkr.get_open_orders.return_value = [
            BrokerOpenOrderDict(
                order_id=44,
                status="Submitted",
                action="SELL",
                quantity=2,
                ticker="MNQ",
                contract_ticker="MNQM6",
                order_type="LMT",
                limit_price=28445.0,
                aux_price=None,
            )
        ]
        mock_ibkr.get_positions.return_value = []

        issues = await service.run_once()
        kinds = {i.kind for i in issues}
        assert "position_mismatch" not in kinds
        assert "ghost_trade" not in kinds
        assert "orphan_order" not in kinds


# =============================================================================
# Check: stale references
# =============================================================================


class TestStaleReferences:
    @pytest.mark.asyncio
    async def test_flags_stop_filled_but_trade_still_open(
        self, service, mock_ibkr, mock_trade_repo
    ):
        tid = uuid4()
        mock_trade_repo.get_active_trades.return_value = [
            make_trade(trade_id=tid, ibkr_entry_order_id=44, ibkr_stop_order_id=45)
        ]
        # Include a position so we don't trigger position_mismatch / ghost_trade
        mock_ibkr.get_positions.return_value = [
            BrokerPositionDict(ticker="MNQ", quantity=2, avg_cost=27100, unrealized_pnl=0)
        ]
        mock_ibkr.get_order_status = AsyncMock(
            return_value={"status": "Filled", "filled": 2, "remaining": 0, "avgFillPrice": 27100}
        )

        issues = await service.run_once()
        stale = [i for i in issues if i.kind == "stale_ref"]

        assert len(stale) == 1
        assert "stale_ref" in stale[0].signature
        assert "45" in stale[0].signature

    @pytest.mark.asyncio
    async def test_no_flag_when_stop_still_submitted(self, service, mock_ibkr, mock_trade_repo):
        mock_trade_repo.get_active_trades.return_value = [
            make_trade(ibkr_entry_order_id=44, ibkr_stop_order_id=45)
        ]
        mock_ibkr.get_positions.return_value = [
            BrokerPositionDict(ticker="MNQ", quantity=2, avg_cost=27100, unrealized_pnl=0)
        ]
        mock_ibkr.get_order_status = AsyncMock(
            return_value={"status": "Submitted", "filled": 0, "remaining": 2, "avgFillPrice": 0}
        )

        issues = await service.run_once()
        assert [i for i in issues if i.kind == "stale_ref"] == []


# =============================================================================
# Check: unprotected position — bdb706db regression
# =============================================================================


class TestUnprotectedPosition:
    """Open trade with no live stop AND no live TPs at IBKR.

    The bdb706db scenario: production INSERT defaulted bracket_state to
    'closed' (migration 137 bug), submit_bracket's CAS to 'awaiting_entry'
    silently failed but parent placed anyway, on_entry_fill's CAS to
    'placing_exits' silently failed → exits never placed → position naked.
    The other 4 reconciliation checks all stayed silent through this; this
    check is the one that catches it.
    """

    @pytest.mark.asyncio
    async def test_flags_open_trade_with_no_stop_and_no_tps(
        self, service, mock_ibkr, mock_trade_repo
    ):
        tid = uuid4()
        mock_trade_repo.get_active_trades.return_value = [
            make_trade(trade_id=tid, ibkr_stop_order_id=None, ibkr_tp_order_ids={})
        ]
        # Position consistent with Keryx — so position_mismatch / ghost_trade stay quiet
        mock_ibkr.get_positions.return_value = [
            BrokerPositionDict(ticker="MNQ", quantity=2, avg_cost=27100, unrealized_pnl=0)
        ]
        mock_ibkr.get_open_orders.return_value = []

        issues = await service.run_once()
        unprotected = [i for i in issues if i.kind == "unprotected_position"]

        assert len(unprotected) == 1
        assert unprotected[0].signature == f"unprotected_position:{str(tid)[:8]}"
        assert "NO WORKING EXITS" in unprotected[0].summary

    @pytest.mark.asyncio
    async def test_flags_when_stop_terminal_and_tps_terminal(
        self, service, mock_ibkr, mock_trade_repo
    ):
        """Stop and TPs were placed, but all are now Cancelled/Filled.

        Could happen if the OCA group cancelled itself due to broker error
        and Keryx didn't react. Position is still open, so it's naked.
        """
        mock_trade_repo.get_active_trades.return_value = [
            make_trade(
                ibkr_stop_order_id=45,
                ibkr_tp_order_ids={"46": {"quantity": 1}, "47": {"quantity": 1}},
            )
        ]
        mock_ibkr.get_positions.return_value = [
            BrokerPositionDict(ticker="MNQ", quantity=2, avg_cost=27100, unrealized_pnl=0)
        ]
        mock_ibkr.get_open_orders.return_value = []
        # All exits are Cancelled — the bdb706db cousin where exits were
        # placed but later cancelled by the broker without Keryx noticing.
        mock_ibkr.get_order_status = AsyncMock(
            return_value={"status": "Cancelled", "filled": 0, "remaining": 2, "avgFillPrice": 0}
        )

        issues = await service.run_once()
        unprotected = [i for i in issues if i.kind == "unprotected_position"]

        assert len(unprotected) == 1

    @pytest.mark.asyncio
    async def test_no_flag_when_stop_is_alive(self, service, mock_ibkr, mock_trade_repo):
        """At least the stop is working — that's protected enough to not page."""
        mock_trade_repo.get_active_trades.return_value = [
            make_trade(ibkr_stop_order_id=45, ibkr_tp_order_ids={})
        ]
        mock_ibkr.get_positions.return_value = [
            BrokerPositionDict(ticker="MNQ", quantity=2, avg_cost=27100, unrealized_pnl=0)
        ]
        mock_ibkr.get_order_status = AsyncMock(
            return_value={"status": "PreSubmitted", "filled": 0, "remaining": 2, "avgFillPrice": 0}
        )

        issues = await service.run_once()
        assert [i for i in issues if i.kind == "unprotected_position"] == []

    @pytest.mark.asyncio
    async def test_no_flag_when_at_least_one_tp_is_alive(self, service, mock_ibkr, mock_trade_repo):
        """Stop missing, but a TP is live — still considered protected (not naked)."""
        mock_trade_repo.get_active_trades.return_value = [
            make_trade(ibkr_stop_order_id=None, ibkr_tp_order_ids={"46": {"quantity": 2}})
        ]
        mock_ibkr.get_positions.return_value = [
            BrokerPositionDict(ticker="MNQ", quantity=2, avg_cost=27100, unrealized_pnl=0)
        ]
        mock_ibkr.get_order_status = AsyncMock(
            return_value={"status": "Submitted", "filled": 0, "remaining": 2, "avgFillPrice": 0}
        )

        issues = await service.run_once()
        assert [i for i in issues if i.kind == "unprotected_position"] == []

    @pytest.mark.asyncio
    async def test_skips_non_open_statuses(self, service, mock_ibkr, mock_trade_repo):
        """Only status='open' trades are checked for unprotected exposure.

        Post-migration 145: bracket-level transients (awaiting_entry, modifying,
        placing_exits) are derived per-bracket; the unprotected gate now keys
        on trade.status. 'pending' (entry not yet filled) and 'closing' (exit
        in flight) legitimately lack live exits and must not page.
        """
        mock_ibkr.get_positions.return_value = [
            BrokerPositionDict(ticker="MNQ", quantity=2, avg_cost=27100, unrealized_pnl=0)
        ]

        for transient_status in ("pending", "closing"):
            mock_trade_repo.get_active_trades.return_value = [
                make_trade(
                    status=transient_status,
                    ibkr_stop_order_id=None,
                    ibkr_tp_order_ids={},
                )
            ]
            issues = await service.run_once()
            unprotected = [i for i in issues if i.kind == "unprotected_position"]
            assert unprotected == [], (
                f"Should not flag status={transient_status!r} as unprotected — "
                f"these states legitimately lack live exits during transitions"
            )

    @pytest.mark.asyncio
    async def test_skips_zero_remaining_quantity(self, service, mock_ibkr, mock_trade_repo):
        """remaining_quantity=0 means the position is already closed — no exposure to protect."""
        mock_trade_repo.get_active_trades.return_value = [
            make_trade(
                quantity=2, remaining_quantity=0, ibkr_stop_order_id=None, ibkr_tp_order_ids={}
            )
        ]
        mock_ibkr.get_positions.return_value = []

        issues = await service.run_once()
        assert [i for i in issues if i.kind == "unprotected_position"] == []

    @pytest.mark.asyncio
    async def test_signature_per_trade_for_dedup(self, service, mock_ibkr, mock_trade_repo):
        """Multiple naked trades produce distinct signatures so dedup doesn't merge them."""
        tid_a = uuid4()
        tid_b = uuid4()
        mock_trade_repo.get_active_trades.return_value = [
            make_trade(trade_id=tid_a, ibkr_stop_order_id=None, ibkr_tp_order_ids={}),
            make_trade(trade_id=tid_b, ibkr_stop_order_id=None, ibkr_tp_order_ids={}),
        ]
        mock_ibkr.get_positions.return_value = [
            BrokerPositionDict(ticker="MNQ", quantity=4, avg_cost=27100, unrealized_pnl=0)
        ]

        issues = await service.run_once()
        unprotected = [i for i in issues if i.kind == "unprotected_position"]
        sigs = {i.signature for i in unprotected}
        assert len(sigs) == 2
        assert f"unprotected_position:{str(tid_a)[:8]}" in sigs
        assert f"unprotected_position:{str(tid_b)[:8]}" in sigs

    @pytest.mark.asyncio
    async def test_no_flag_for_cancelled_entry_sibling_bracket(
        self, service, mock_ibkr, mock_trade_repo
    ):
        """LMT first-fill-wins leaves a cancelled-entry bracket — not naked.

        Trade 77a83da6 (2026-06-15): a 2-contract LMT entry decomposed into two
        qty=1 parents. Bracket A's entry filled and its stop stayed alive;
        bracket B's entry was cancelled by first-fill-wins, taking its already-
        placed SL/TP children Cancelled with it. Those child ids linger on the
        bracket row, so before the entry-status carve-out the guard read
        bracket B (both children dead) as naked and paged falsely. Bracket B
        never opened a contract, so it holds nothing to protect.
        """
        tid = uuid4()
        mock_trade_repo.get_active_trades.return_value = [
            make_trade(trade_id=tid, quantity=2, remaining_quantity=1)
        ]
        bracket_a = {
            "id": uuid4(),
            "trade_id": tid,
            "tp_rank": 1,
            "quantity": 1,
            "ibkr_entry_order_id": 1551,
            "ibkr_stop_order_id": 1552,
            "ibkr_tp_order_id": 1553,
        }
        bracket_b = {
            "id": uuid4(),
            "trade_id": tid,
            "tp_rank": 2,
            "quantity": 1,
            "ibkr_entry_order_id": 1554,
            "ibkr_stop_order_id": 1555,
            "ibkr_tp_order_id": 1556,
        }
        mock_trade_repo.get_brackets_for_trades = AsyncMock(
            return_value={tid: [bracket_a, bracket_b]}
        )
        mock_ibkr.get_positions.return_value = [
            BrokerPositionDict(ticker="MNQ", quantity=1, avg_cost=30859, unrealized_pnl=0)
        ]
        mock_ibkr.get_open_orders.return_value = []

        alive = {"status": "Submitted", "filled": 0, "remaining": 1, "avgFillPrice": 0}
        filled = {"status": "Filled", "filled": 1, "remaining": 0, "avgFillPrice": 30859.75}
        cancelled = {"status": "Cancelled", "filled": 0, "remaining": 0, "avgFillPrice": 0}
        statuses = {1551: filled, 1552: alive, 1553: cancelled}
        statuses.update({1554: cancelled, 1555: cancelled, 1556: cancelled})
        mock_ibkr.get_order_status = AsyncMock(side_effect=lambda oid: statuses.get(oid))

        issues = await service.run_once()
        assert [i for i in issues if i.kind == "unprotected_position"] == []

    @pytest.mark.asyncio
    async def test_still_flags_when_entry_filled_but_children_dead(
        self, service, mock_ibkr, mock_trade_repo
    ):
        """The genuine naked case survives the cancelled-entry carve-out.

        Entry Filled (a contract is held) but both SL and TP went terminal —
        the bdb706db shape. Suppression keys on a *cancelled* entry, so a
        Filled entry with dead children still pages.
        """
        tid = uuid4()
        mock_trade_repo.get_active_trades.return_value = [
            make_trade(trade_id=tid, quantity=1, remaining_quantity=1)
        ]
        bracket = {
            "id": uuid4(),
            "trade_id": tid,
            "tp_rank": 1,
            "quantity": 1,
            "ibkr_entry_order_id": 1601,
            "ibkr_stop_order_id": 1602,
            "ibkr_tp_order_id": 1603,
        }
        mock_trade_repo.get_brackets_for_trades = AsyncMock(return_value={tid: [bracket]})
        mock_ibkr.get_positions.return_value = [
            BrokerPositionDict(ticker="MNQ", quantity=1, avg_cost=27100, unrealized_pnl=0)
        ]
        mock_ibkr.get_open_orders.return_value = []

        statuses = {
            1601: {"status": "Filled", "filled": 1, "remaining": 0, "avgFillPrice": 27100},
            1602: {"status": "Cancelled", "filled": 0, "remaining": 1, "avgFillPrice": 0},
            1603: {"status": "Cancelled", "filled": 0, "remaining": 1, "avgFillPrice": 0},
        }
        mock_ibkr.get_order_status = AsyncMock(side_effect=lambda oid: statuses.get(oid))

        issues = await service.run_once()
        unprotected = [i for i in issues if i.kind == "unprotected_position"]
        assert len(unprotected) == 1
        assert unprotected[0].signature == f"unprotected_position:{str(tid)[:8]}"


# =============================================================================
# Check: rth_only_during_on (IBKR-mobile RTH-only order during overnight)
# =============================================================================


class TestRthOnlyDuringOn:
    """Manual IBKR orders with outside_rth=false can't fill outside RTH.

    Keryx-issued orders (client_id=1) skip the check; only manual / mobile
    orders trip it.
    """

    # 22:00 PT (ON) and 10:00 PT (inside RTH). PT_TZ is the canonical alias
    # for the project's PT timezone (see utils/time.py).
    _ON_PT = pytz.timezone("America/Los_Angeles").localize(datetime(2026, 5, 10, 22, 0))
    _RTH_PT = pytz.timezone("America/Los_Angeles").localize(datetime(2026, 5, 12, 10, 0))

    @staticmethod
    def _mobile_order(**kw):
        defaults = dict(
            order_id=200,
            client_id=0,
            status="Submitted",
            action="SELL",
            quantity=1,
            ticker="MNQ",
            contract_ticker="MNQM6",
            order_type="STP",
            limit_price=None,
            aux_price=27000,
            outside_rth=False,
        )
        defaults.update(kw)
        return BrokerOpenOrderDict(**defaults)

    @pytest.mark.asyncio
    async def test_flags_mobile_rth_only_order_during_on(self, service):
        with patch(
            "services.ibkr_positions_reconciliation_service.now_pt", return_value=self._ON_PT
        ):
            issues = service._check_rth_only_during_on([self._mobile_order()])
        assert len(issues) == 1
        assert issues[0].kind == "rth_only_during_on"
        assert issues[0].signature == "rth_only_during_on:200"
        assert "outside_rth=false" in issues[0].summary

    @pytest.mark.asyncio
    async def test_silent_during_rth(self, service):
        with patch(
            "services.ibkr_positions_reconciliation_service.now_pt", return_value=self._RTH_PT
        ):
            issues = service._check_rth_only_during_on([self._mobile_order()])
        assert issues == []

    @pytest.mark.asyncio
    async def test_keryx_orders_skipped(self, service):
        with patch(
            "services.ibkr_positions_reconciliation_service.now_pt", return_value=self._ON_PT
        ):
            issues = service._check_rth_only_during_on([self._mobile_order(client_id=1)])
        assert issues == []

    @pytest.mark.asyncio
    async def test_outside_rth_true_skipped(self, service):
        with patch(
            "services.ibkr_positions_reconciliation_service.now_pt", return_value=self._ON_PT
        ):
            issues = service._check_rth_only_during_on([self._mobile_order(outside_rth=True)])
        assert issues == []


# =============================================================================
# Filtering: backtest and closing trades are excluded
# =============================================================================


class TestExclusions:
    @pytest.mark.asyncio
    async def test_backtest_trades_ignored(self, service, mock_ibkr, mock_trade_repo):
        mock_trade_repo.get_active_trades.return_value = [
            make_trade(ticker="MNQ", backtest_run_id=uuid4())
        ]
        mock_ibkr.get_positions.return_value = []

        issues = await service.run_once()
        # Backtest trade shouldn't trigger ghost_trade or position_mismatch
        assert [i for i in issues if i.kind in ("ghost_trade", "position_mismatch")] == []

    @pytest.mark.asyncio
    async def test_closing_status_trades_ignored(self, service, mock_ibkr, mock_trade_repo):
        """Trades mid-close are expected to diverge briefly; don't page on them."""
        mock_trade_repo.get_active_trades.return_value = [
            make_trade(ticker="MNQ", status="closing")
        ]
        mock_ibkr.get_positions.return_value = []

        issues = await service.run_once()
        assert issues == []


# =============================================================================
# De-dup / cadence / ack logic
# =============================================================================


class TestAlertCadence:
    @pytest.mark.asyncio
    async def test_first_occurrence_fires_alert(self, service, mock_trade_repo, mock_ibkr):
        mock_ibkr.get_open_orders.return_value = [
            BrokerOpenOrderDict(
                order_id=99,
                status="Submitted",
                action="SELL",
                quantity=1,
                ticker="MNQ",
                contract_ticker="MNQM6",
                order_type="LMT",
                limit_price=27000,
                aux_price=None,
            )
        ]

        with patch(
            "services.ibkr_positions_reconciliation_service.send_push", new_callable=AsyncMock
        ) as mock_push:
            issues = await service.run_once()
            await service._process_alerts(issues, alert_cadence_seconds=300)

        assert mock_push.call_count == 1
        _, kwargs = mock_push.call_args
        assert kwargs["priority"] == 2

    @pytest.mark.asyncio
    async def test_same_issue_within_cadence_does_not_refire(self, service, mock_ibkr):
        issue = ReconciliationIssue(
            kind="orphan_order", signature="orphan_order:99", summary="sum", detail="detail"
        )
        with patch(
            "services.ibkr_positions_reconciliation_service.send_push", new_callable=AsyncMock
        ) as mock_push:
            await service._process_alerts([issue], alert_cadence_seconds=300)
            assert mock_push.call_count == 1
            # Immediate second call — within cadence, should not re-fire
            await service._process_alerts([issue], alert_cadence_seconds=300)
            assert mock_push.call_count == 1

    @pytest.mark.asyncio
    async def test_same_issue_after_cadence_refires(self, service):
        """After the effective cadence elapses, a persistent issue re-fires."""
        issue = ReconciliationIssue(
            kind="orphan_order", signature="orphan_order:99", summary="sum", detail="detail"
        )
        base = 300
        with patch(
            "services.ibkr_positions_reconciliation_service.send_push", new_callable=AsyncMock
        ) as mock_push:
            await service._process_alerts([issue], alert_cadence_seconds=base)
            service._last_alerted_at[issue.signature] = datetime.now(timezone.utc) - timedelta(
                seconds=base * 2 + 1
            )
            await service._process_alerts([issue], alert_cadence_seconds=base)
            assert mock_push.call_count == 2

    @pytest.mark.asyncio
    async def test_ack_silences_issue(self, service):
        issue = ReconciliationIssue(
            kind="orphan_order", signature="orphan_order:99", summary="sum", detail="detail"
        )
        service.ack("orphan_order:99", minutes=30)
        with patch(
            "services.ibkr_positions_reconciliation_service.send_push", new_callable=AsyncMock
        ) as mock_push:
            await service._process_alerts([issue], alert_cadence_seconds=300)
            assert mock_push.call_count == 0

    @pytest.mark.asyncio
    async def test_resolved_issue_clears_state(self, service):
        """When an issue resolves and then recurs, the recurrence should fire immediately."""
        issue = ReconciliationIssue(
            kind="orphan_order", signature="orphan_order:99", summary="sum", detail="detail"
        )
        with patch(
            "services.ibkr_positions_reconciliation_service.send_push", new_callable=AsyncMock
        ) as mock_push:
            await service._process_alerts([issue], alert_cadence_seconds=300)
            assert mock_push.call_count == 1
            # Issue resolves
            await service._process_alerts([], alert_cadence_seconds=300)
            # Issue recurs — should fire again immediately (cadence state was cleared)
            await service._process_alerts([issue], alert_cadence_seconds=300)
            assert mock_push.call_count == 2

    @pytest.mark.asyncio
    async def test_consecutive_firings_apply_exponential_backoff(self, service):
        """Persistent signatures dampen at 2× per consecutive fire, capped."""
        from services.ibkr_positions_reconciliation_service import MAX_ALERT_CADENCE_SECONDS

        issue = ReconciliationIssue(
            kind="position_mismatch",
            signature="position_mismatch:MNQ",
            summary="sum",
            detail="detail",
        )
        base = 1800
        with patch(
            "services.ibkr_positions_reconciliation_service.send_push", new_callable=AsyncMock
        ) as mock_push:
            await service._process_alerts([issue], alert_cadence_seconds=base)
            assert mock_push.call_count == 1
            assert service._consecutive_alert_count[issue.signature] == 1

            # After base seconds have elapsed, effective cadence is base*2 — still blocked.
            service._last_alerted_at[issue.signature] = datetime.now(timezone.utc) - timedelta(
                seconds=base + 1
            )
            await service._process_alerts([issue], alert_cadence_seconds=base)
            assert mock_push.call_count == 1, "second fire should require 2× base cadence"

            # Push the timestamp back beyond 2× base — second fire allowed.
            service._last_alerted_at[issue.signature] = datetime.now(timezone.utc) - timedelta(
                seconds=base * 2 + 1
            )
            await service._process_alerts([issue], alert_cadence_seconds=base)
            assert mock_push.call_count == 2
            assert service._consecutive_alert_count[issue.signature] == 2

            # Third fire needs 4× base — but capped at MAX_ALERT_CADENCE_SECONDS.
            cap = MAX_ALERT_CADENCE_SECONDS
            service._last_alerted_at[issue.signature] = datetime.now(timezone.utc) - timedelta(
                seconds=cap + 1
            )
            await service._process_alerts([issue], alert_cadence_seconds=base)
            assert mock_push.call_count == 3

    @pytest.mark.asyncio
    async def test_resolution_resets_backoff(self, service):
        """When a signature clears, backoff state resets so a recurrence fires at base."""
        issue = ReconciliationIssue(
            kind="position_mismatch",
            signature="position_mismatch:MNQ",
            summary="sum",
            detail="detail",
        )
        with patch(
            "services.ibkr_positions_reconciliation_service.send_push", new_callable=AsyncMock
        ) as mock_push:
            await service._process_alerts([issue], alert_cadence_seconds=300)
            service._last_alerted_at[issue.signature] = datetime.now(timezone.utc) - timedelta(
                seconds=601
            )
            await service._process_alerts([issue], alert_cadence_seconds=300)
            assert mock_push.call_count == 2
            assert service._consecutive_alert_count[issue.signature] == 2

            # Issue clears
            await service._process_alerts([], alert_cadence_seconds=300)
            assert issue.signature not in service._consecutive_alert_count

            # Recurrence fires at BASE cadence, not 4× base
            await service._process_alerts([issue], alert_cadence_seconds=300)
            assert mock_push.call_count == 3


# =============================================================================
# Connection handling
# =============================================================================


class TestConnectionHandling:
    @pytest.mark.asyncio
    async def test_disconnected_returns_no_issues(self, service, mock_ibkr):
        """Skip a cycle if IBKR is disconnected — don't page on transient drops."""
        mock_ibkr.is_connected.return_value = False
        issues = await service.run_once()
        assert issues == []


# =============================================================================
# Grace-period re-check (transient divergences during close-path commit)
# =============================================================================


class TestConfirmGracePeriod:
    """Issues only fire if they persist through a re-check.

    Witnessed on 2026-04-30 trade 6e97dd46: close path was mid-commit
    (status=closed already=open still, ibkr_stop_order_id stale)
    and the watchdog fired stale_ref + unprotected_position alerts that
    self-cleared seconds later.
    """

    @pytest.mark.asyncio
    async def test_transient_issue_cleared_on_recheck_does_not_fire(self, service):
        first = [
            ReconciliationIssue(
                kind="stale_ref", signature="stale_ref:abc:stop:1", summary="x", detail="y"
            )
        ]
        # Mock run_once: first call returns the issue, second call returns clean.
        service.run_once = AsyncMock(side_effect=[[]])  # second poll
        confirmed = await service._confirm_issues(first, delay_seconds=0)
        assert confirmed == []

    @pytest.mark.asyncio
    async def test_persistent_issue_kept_after_recheck(self, service):
        issue = ReconciliationIssue(
            kind="ghost_trade", signature="ghost_trade:abc", summary="x", detail="y"
        )
        service.run_once = AsyncMock(return_value=[issue])
        confirmed = await service._confirm_issues([issue], delay_seconds=0)
        assert confirmed == [issue]

    @pytest.mark.asyncio
    async def test_partial_persistence_only_keeps_persistent_signatures(self, service):
        a = ReconciliationIssue(
            kind="stale_ref", signature="stale_ref:a:stop:1", summary="x", detail="y"
        )
        b = ReconciliationIssue(
            kind="stale_ref", signature="stale_ref:b:stop:2", summary="x", detail="y"
        )
        # Second poll: only b persists.
        service.run_once = AsyncMock(return_value=[b])
        confirmed = await service._confirm_issues([a, b], delay_seconds=0)
        assert confirmed == [b]

    @pytest.mark.asyncio
    async def test_stop_event_during_grace_window_returns_empty(self, service):
        issue = ReconciliationIssue(
            kind="ghost_trade", signature="ghost_trade:abc", summary="x", detail="y"
        )
        service._stop_event.set()
        confirmed = await service._confirm_issues([issue], delay_seconds=0)
        assert confirmed == []


# =============================================================================
# Auto-close on confirmed-flat
# =============================================================================


def make_fill(*, fill_id=None, quantity=2.0, price=28430.0, side="SLD", executed_at=None):
    return {
        "id": fill_id or uuid4(),
        "quantity": quantity,
        "price": price,
        "side": side,
        "executed_at": executed_at or datetime(2026, 5, 6, 14, 17, 0, tzinfo=timezone.utc),
    }


@pytest.fixture
def mock_executions_repo():
    repo = MagicMock()
    repo.get_attributable_close_fills = AsyncMock(return_value=[])
    return repo


@pytest.fixture
def mock_trade_service():
    svc = MagicMock()
    svc.close_from_manual_fills = AsyncMock(return_value={"id": uuid4(), "status": "closed"})
    # Race-stuck recovery: default returns None so the path is a no-op
    # unless the test wires a successful close.
    svc.close_from_existing_exits = AsyncMock(return_value=None)
    # Post-migration 145: _collect_known_order_ids walks the exit-leg rows
    # via trade_service.repos.keryx_orders. Wire the chain with
    # AsyncMock so the reconciler can `await ...get_for_trade(tid)` without
    # crashing in unit tests that don't care about exit-leg attribution.
    svc.repos = MagicMock()
    svc.repos.keryx_orders = MagicMock()
    svc.repos.keryx_orders.get_for_trade = AsyncMock(return_value=[])
    return svc


@pytest.fixture
def auto_close_service(mock_ibkr, mock_trade_repo, mock_executions_repo, mock_trade_service):
    return IBKRPositionsReconciliationService(
        mock_ibkr,
        mock_trade_repo,
        executions_repo=mock_executions_repo,
        trade_service=mock_trade_service,
    )


@pytest.fixture
def mock_ibkr_orders_repo():
    repo = MagicMock()
    repo.get_by_order_ids = AsyncMock(return_value={})
    return repo


@pytest.fixture
def phantom_service(
    mock_ibkr, mock_trade_repo, mock_executions_repo, mock_trade_service, mock_ibkr_orders_repo
):
    """Reconciler with the ibkr_orders mirror wired — the broker-truth source
    the phantom-pending 'has position' check uses to tell a cancelled-entry
    stuck-pending trade (the position is some other trade's) from a genuine
    lost fill (the position may be ours)."""
    return IBKRPositionsReconciliationService(
        mock_ibkr,
        mock_trade_repo,
        executions_repo=mock_executions_repo,
        trade_service=mock_trade_service,
        ibkr_orders_repo=mock_ibkr_orders_repo,
    )


class TestAutoCloseOnFlat:
    @pytest.mark.asyncio
    async def test_first_sighting_does_not_trigger_close(
        self, auto_close_service, mock_ibkr, mock_trade_repo, mock_trade_service
    ):
        """A flat-IBKR ghost trade on its first poll should fire alerts only —
        the 15s confirm window is the safety floor before any auto-close write."""
        trade = make_trade()
        mock_trade_repo.get_active_trades.return_value = [trade]
        mock_ibkr.get_positions.return_value = []  # IBKR flat

        await auto_close_service.run_once()

        mock_trade_service.close_from_manual_fills.assert_not_called()
        # Tracker recorded the first sighting.
        assert trade["id"] in auto_close_service._flat_first_seen_at

    @pytest.mark.asyncio
    async def test_within_window_does_not_trigger_close(
        self, auto_close_service, mock_ibkr, mock_trade_repo, mock_trade_service
    ):
        """A flat-IBKR ghost trade observed for 5s (under the 15s window) should
        not trigger auto-close yet."""
        trade = make_trade()
        mock_trade_repo.get_active_trades.return_value = [trade]
        mock_ibkr.get_positions.return_value = []
        # Backdate first-seen to 5s ago (still within window).
        auto_close_service._flat_first_seen_at[trade["id"]] = datetime.now(
            timezone.utc
        ) - timedelta(seconds=5)

        await auto_close_service.run_once()

        mock_trade_service.close_from_manual_fills.assert_not_called()

    @pytest.mark.asyncio
    async def test_after_window_with_clean_match_triggers_close(
        self,
        auto_close_service,
        mock_ibkr,
        mock_trade_repo,
        mock_executions_repo,
        mock_trade_service,
    ):
        """Single open trade + qty matches → auto-close fires and ghost_trade /
        position_mismatch / unprotected_position alerts are suppressed."""
        trade = make_trade()
        mock_trade_repo.get_active_trades.return_value = [trade]
        mock_ibkr.get_positions.return_value = []
        mock_executions_repo.get_attributable_close_fills.return_value = [
            make_fill(quantity=2.0, price=28430.0, side="SLD"),
        ]
        # Backdate first-seen to 16s ago (past the 15s window).
        auto_close_service._flat_first_seen_at[trade["id"]] = datetime.now(
            timezone.utc
        ) - timedelta(seconds=16)

        issues = await auto_close_service.run_once()

        mock_trade_service.close_from_manual_fills.assert_awaited_once()
        # Suppressed alert kinds — auto-close resolved the underlying state.
        kinds = {i.kind for i in issues}
        assert "ghost_trade" not in kinds
        assert "position_mismatch" not in kinds
        # Tracker cleared after success.
        assert trade["id"] not in auto_close_service._flat_first_seen_at

    @pytest.mark.asyncio
    async def test_after_window_with_qty_mismatch_emits_specific_alert(
        self,
        auto_close_service,
        mock_ibkr,
        mock_trade_repo,
        mock_executions_repo,
        mock_trade_service,
    ):
        """Trade qty=2 but only 1 contract worth of fills → qty_mismatch alert.
        This is the 'bug, want to know' path — never auto-close on qty mismatch."""
        trade = make_trade(quantity=2)
        mock_trade_repo.get_active_trades.return_value = [trade]
        mock_ibkr.get_positions.return_value = []
        mock_executions_repo.get_attributable_close_fills.return_value = [
            make_fill(quantity=1.0),  # only 1, expected 2
        ]
        auto_close_service._flat_first_seen_at[trade["id"]] = datetime.now(
            timezone.utc
        ) - timedelta(seconds=16)

        issues = await auto_close_service.run_once()

        mock_trade_service.close_from_manual_fills.assert_not_called()
        qty_mismatch = [i for i in issues if i.kind == "auto_close_qty_mismatch"]
        assert len(qty_mismatch) == 1

    @pytest.mark.asyncio
    async def test_after_window_with_no_fills_emits_no_fills_alert(
        self,
        auto_close_service,
        mock_ibkr,
        mock_trade_repo,
        mock_executions_repo,
        mock_trade_service,
    ):
        """No matching unattributed fills found → no_fills alert."""
        trade = make_trade()
        mock_trade_repo.get_active_trades.return_value = [trade]
        mock_ibkr.get_positions.return_value = []
        mock_executions_repo.get_attributable_close_fills.return_value = []
        auto_close_service._flat_first_seen_at[trade["id"]] = datetime.now(
            timezone.utc
        ) - timedelta(seconds=16)

        issues = await auto_close_service.run_once()

        mock_trade_service.close_from_manual_fills.assert_not_called()
        no_fills = [i for i in issues if i.kind == "auto_close_no_fills"]
        assert len(no_fills) == 1

    @pytest.mark.asyncio
    async def test_multiple_open_trades_same_ticker_emits_ambiguous_alert(
        self,
        auto_close_service,
        mock_ibkr,
        mock_trade_repo,
        mock_executions_repo,
        mock_trade_service,
    ):
        """Multiple Keryx open trades on the same ticker → ambiguous, never
        auto-close (FIFO attribution is too risky for P&L). Alert + manual fix."""
        t1 = make_trade(trade_id=uuid4())
        t2 = make_trade(trade_id=uuid4())
        mock_trade_repo.get_active_trades.return_value = [t1, t2]
        mock_ibkr.get_positions.return_value = []
        # Even with fills available, ambiguous case must skip the close path.
        mock_executions_repo.get_attributable_close_fills.return_value = [make_fill()]
        for tid in (t1["id"], t2["id"]):
            auto_close_service._flat_first_seen_at[tid] = datetime.now(timezone.utc) - timedelta(
                seconds=16
            )

        issues = await auto_close_service.run_once()

        mock_trade_service.close_from_manual_fills.assert_not_called()
        ambiguous = [i for i in issues if i.kind == "auto_close_ambiguous"]
        assert len(ambiguous) >= 1

    @pytest.mark.asyncio
    async def test_position_returns_clears_tracker(
        self, auto_close_service, mock_ibkr, mock_trade_repo, mock_trade_service
    ):
        """If IBKR position reappears (e.g. user opened a new manual position on
        the same ticker), drop the tracker so a future flat re-starts the 15s
        window from scratch."""
        trade = make_trade()
        mock_trade_repo.get_active_trades.return_value = [trade]
        # First call: flat → tracker recorded.
        mock_ibkr.get_positions.return_value = []
        await auto_close_service.run_once()
        assert trade["id"] in auto_close_service._flat_first_seen_at

        # Second call: position reappears → tracker cleared.
        mock_ibkr.get_positions.return_value = [
            BrokerPositionDict(ticker="MNQ", quantity=2, avg_cost=28430, unrealized_pnl=0)
        ]
        await auto_close_service.run_once()
        assert trade["id"] not in auto_close_service._flat_first_seen_at

    @pytest.mark.asyncio
    async def test_no_auto_close_when_dependencies_missing(
        self, service, mock_ibkr, mock_trade_repo
    ):
        """Reconciler constructed without executions_repo/trade_service must NOT
        attempt auto-close — backward-compat with main.py wiring drift."""
        trade = make_trade()
        mock_trade_repo.get_active_trades.return_value = [trade]
        mock_ibkr.get_positions.return_value = []

        issues = await service.run_once()
        # Existing alerts still fire; no auto_close_* kinds emitted.
        kinds = {i.kind for i in issues}
        assert not any(k.startswith("auto_close_") for k in kinds)
        assert not service._flat_first_seen_at  # tracker untouched

    @pytest.mark.asyncio
    async def test_race_stuck_recovery_fires_when_exits_cover_initial(
        self,
        auto_close_service,
        mock_ibkr,
        mock_trade_repo,
        mock_executions_repo,
        mock_trade_service,
    ):
        """Defense-in-depth: when ``trade_exits`` already cover the full initial
        quantity (sum >= initial_quantity) and IBKR is flat, the reconciler
        finalizes from existing exits instead of querying broker fills.

        Catches the future regression of the partial-close race (closed at
        the source by commit 7209e7e4): trade_exits rows are recorded but
        the trade-level finalize was lost.
        """
        trade = make_trade(quantity=2)
        trade["initial_quantity"] = 2
        mock_trade_repo.get_active_trades.return_value = [trade]
        mock_ibkr.get_positions.return_value = []
        mock_trade_repo.sum_exit_quantities.return_value = 2  # full coverage
        mock_trade_service.close_from_existing_exits.return_value = {
            "id": trade["id"],
            "status": "closed",
        }
        auto_close_service._flat_first_seen_at[trade["id"]] = datetime.now(
            timezone.utc
        ) - timedelta(seconds=16)

        issues = await auto_close_service.run_once()

        mock_trade_service.close_from_existing_exits.assert_awaited_once_with(trade["id"])
        # Race-stuck path takes precedence — fills-based close must NOT fire.
        mock_trade_service.close_from_manual_fills.assert_not_called()
        # Tracker cleared after success; alerts suppressed.
        assert trade["id"] not in auto_close_service._flat_first_seen_at
        assert not any(i.kind == "ghost_trade" for i in issues)

    @pytest.mark.asyncio
    async def test_race_stuck_recovery_falls_through_when_recovery_fails(
        self,
        auto_close_service,
        mock_ibkr,
        mock_trade_repo,
        mock_executions_repo,
        mock_trade_service,
    ):
        """If close_from_existing_exits returns None (e.g. trade no longer open),
        the reconciler falls through to the existing fills-based path. Lets the
        operator choose either recovery without locking the alert pipeline.
        """
        trade = make_trade(quantity=2)
        trade["initial_quantity"] = 2
        mock_trade_repo.get_active_trades.return_value = [trade]
        mock_ibkr.get_positions.return_value = []
        mock_trade_repo.sum_exit_quantities.return_value = 2
        # Recovery returns None — fall through.
        mock_trade_service.close_from_existing_exits.return_value = None
        # Fills path is wired with a clean match.
        mock_executions_repo.get_attributable_close_fills.return_value = [
            make_fill(quantity=2.0, side="SLD"),
        ]
        auto_close_service._flat_first_seen_at[trade["id"]] = datetime.now(
            timezone.utc
        ) - timedelta(seconds=16)

        await auto_close_service.run_once()

        mock_trade_service.close_from_existing_exits.assert_awaited_once_with(trade["id"])
        # Fills path runs as fallback.
        mock_trade_service.close_from_manual_fills.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_race_stuck_recovery_skipped_when_sum_below_initial(
        self,
        auto_close_service,
        mock_ibkr,
        mock_trade_repo,
        mock_executions_repo,
        mock_trade_service,
    ):
        """Partial trade_exits coverage (sum < initial) is the wrong shape for
        race-stuck recovery — that's State A from the original race, where
        a fill went missing. The fills-based path must drive the close instead.
        """
        trade = make_trade(quantity=2)
        trade["initial_quantity"] = 2
        mock_trade_repo.get_active_trades.return_value = [trade]
        mock_ibkr.get_positions.return_value = []
        mock_trade_repo.sum_exit_quantities.return_value = 1  # partial only
        mock_executions_repo.get_attributable_close_fills.return_value = [
            make_fill(quantity=2.0, side="SLD"),
        ]
        auto_close_service._flat_first_seen_at[trade["id"]] = datetime.now(
            timezone.utc
        ) - timedelta(seconds=16)

        await auto_close_service.run_once()

        # Race-stuck branch must not even attempt — sum is below initial.
        mock_trade_service.close_from_existing_exits.assert_not_called()
        mock_trade_service.close_from_manual_fills.assert_awaited_once()


# =============================================================================
# Check: phantom pending entries
#
# A live trade stuck in status='pending' whose entry order was bound to an
# ibkr_order_id but which the broker has NO record of — the 2026-06-04
# e7798dc5 incident: a bracket placeOrder issued into a half-open ("zombie")
# IBKR socket. The order id was consumed and bound, placeOrder returned with
# no exception, but nothing reached IBKR — no openOrder, no fill, no error.
# The pending→open promotion event never came, so the trade sat forever.
#
# Safety crux: a legitimately-resting pending entry (operator LMT below
# market, or an unfilled MKT) is `status='pending'`, `manual=False`, and
# bound to an oid — INDISTINGUISHABLE from a phantom by status/manual alone
# (manual is vestigial, always False). The ONLY safe discriminator is IBKR
# truth: a real resting entry appears in get_open_orders; a phantom has zero
# broker footprint. And a trade with a live POSITION must never be cancelled.
# =============================================================================


def make_pending_candidate(
    *,
    trade_id=None,
    ticker="MNQ",
    direction="long",
    entry_oid=950,
    opened_at=None,
):
    """A row as returned by TradeRepository.get_pending_trades_older_than:
    the trade columns plus the entry leg's ibkr_order_id (LATERAL)."""
    return {
        "id": trade_id or uuid4(),
        "ticker": ticker,
        "contract_ticker": "MNQM6",
        "direction": direction,
        "status": "pending",
        "initial_quantity": 2,
        "remaining_quantity": 2,
        "entry_ibkr_order_id": entry_oid,
        "backtest_run_id": None,
        "opened_at": opened_at or datetime(2026, 6, 4, 4, 15, tzinfo=timezone.utc),
    }


def make_open_order(*, order_id, ticker="MNQ", action="BUY", order_type="LMT"):
    return BrokerOpenOrderDict(
        order_id=order_id,
        status="PreSubmitted",
        action=action,
        quantity=2,
        ticker=ticker,
        contract_ticker="MNQM6",
        order_type=order_type,
        limit_price=28000.0,
        aux_price=None,
    )


class TestPhantomPendingEntries:
    @pytest.mark.asyncio
    async def test_no_trade_service_is_noop(self, service, mock_trade_repo):
        """Without a wired trade_service the check can't cancel, so it must
        not even query candidates — the plain reconciler stays inert."""
        await service.run_once()
        mock_trade_repo.get_pending_trades_older_than.assert_not_called()
        mock_trade_repo.cancel_trade.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_candidates_no_action(self, auto_close_service, mock_trade_repo):
        mock_trade_repo.get_pending_trades_older_than.return_value = []
        issues = await auto_close_service.run_once()
        mock_trade_repo.cancel_trade.assert_not_called()
        assert [i for i in issues if i.kind.startswith("phantom_pending")] == []

    @pytest.mark.asyncio
    async def test_phantom_first_sighting_does_not_cancel(
        self, auto_close_service, mock_ibkr, mock_trade_repo
    ):
        """First poll of a phantom records the confirm-window tracker but does
        NOT cancel — the 15s window guards against racing an in-flight fill."""
        cand = make_pending_candidate(entry_oid=950)
        mock_trade_repo.get_pending_trades_older_than.return_value = [cand]
        mock_ibkr.get_open_orders.return_value = []  # entry not at broker
        mock_ibkr.get_positions.return_value = []  # no position

        await auto_close_service.run_once()

        mock_trade_repo.cancel_trade.assert_not_called()
        assert cand["id"] in auto_close_service._phantom_first_seen_at

    @pytest.mark.asyncio
    async def test_phantom_after_confirm_window_cancels(
        self, auto_close_service, mock_ibkr, mock_trade_repo
    ):
        cand = make_pending_candidate(entry_oid=950)
        mock_trade_repo.get_pending_trades_older_than.return_value = [cand]
        mock_ibkr.get_open_orders.return_value = []
        mock_ibkr.get_positions.return_value = []
        # Backdate first-seen past the 15s confirm window.
        auto_close_service._phantom_first_seen_at[cand["id"]] = datetime.now(
            timezone.utc
        ) - timedelta(seconds=16)

        with patch(
            "services.ibkr_positions_reconciliation_service.send_push",
            new_callable=AsyncMock,
        ) as mock_push:
            await auto_close_service.run_once()

        mock_trade_repo.cancel_trade.assert_awaited_once_with(cand["id"])
        # Priority-1 notify fired (operator should learn a placement was lost).
        assert mock_push.call_count == 1
        assert mock_push.call_args.kwargs["priority"] == 1
        # Tracker cleared after the cancel.
        assert cand["id"] not in auto_close_service._phantom_first_seen_at

    @pytest.mark.asyncio
    async def test_phantom_cancels_bound_broker_orders_before_db_flip(
        self, auto_close_service, mock_ibkr, mock_trade_repo
    ):
        """Defense-in-depth for the dea8ba67 (2026-06-16) incident: before
        flipping the trade to 'cancelled', the reconciler MUST cancel every
        broker order bound to the phantom's brackets. Otherwise a
        misclassification (a live resting bracket the open-orders fetch still
        missed) is orphaned at IBKR — untracked and still able to fill.

        Naked-safe: branch 2 already proved no position exists, so cancelling
        the bound entry/children cannot strand a position. A true phantom has
        nothing live, so the cancels are harmless no-ops."""
        cand = make_pending_candidate(entry_oid=1718)
        mock_trade_repo.get_pending_trades_older_than.return_value = [cand]
        mock_ibkr.get_open_orders.return_value = []
        mock_ibkr.get_positions.return_value = []
        # The exact dea8ba67 leg set: two brackets, entry+SL+TP each.
        mock_trade_repo.get_brackets_for_trade.side_effect = None
        mock_trade_repo.get_brackets_for_trade.return_value = [
            {
                "id": uuid4(),
                "ibkr_entry_order_id": 1718,
                "ibkr_stop_order_id": 1719,
                "ibkr_tp_order_id": 1720,
            },
            {
                "id": uuid4(),
                "ibkr_entry_order_id": 1721,
                "ibkr_stop_order_id": 1722,
                "ibkr_tp_order_id": 1723,
            },
        ]
        auto_close_service._phantom_first_seen_at[cand["id"]] = datetime.now(
            timezone.utc
        ) - timedelta(seconds=16)

        manager = MagicMock()
        manager.attach_mock(mock_ibkr.cancel_order, "cancel")
        manager.attach_mock(mock_trade_repo.cancel_trade, "flip")

        with patch(
            "services.ibkr_positions_reconciliation_service.send_push",
            new_callable=AsyncMock,
        ):
            await auto_close_service.run_once()

        # Every bound broker order was cancelled.
        cancelled = {c.args[0] for c in mock_ibkr.cancel_order.await_args_list}
        assert cancelled == {1718, 1719, 1720, 1721, 1722, 1723}
        # And the DB flip still happened — exactly once.
        mock_trade_repo.cancel_trade.assert_awaited_once_with(cand["id"])
        # Ordering invariant: all broker cancels precede the DB flip, so a
        # misclassification can never leave a live order orphaned.
        kinds = [c[0] for c in manager.mock_calls if c[0] in ("cancel", "flip")]
        assert "flip" in kinds
        flip_idx = kinds.index("flip")
        cancel_idxs = [i for i, k in enumerate(kinds) if k == "cancel"]
        assert cancel_idxs and max(cancel_idxs) < flip_idx

    @pytest.mark.asyncio
    async def test_working_entry_at_ibkr_is_spared(
        self, auto_close_service, mock_ibkr, mock_trade_repo
    ):
        """The operator-LMT-pending protection: a resting entry that is live at
        IBKR is NEVER a phantom, even aged past the window. This is the case
        that status/manual alone cannot distinguish from a phantom."""
        cand = make_pending_candidate(entry_oid=950)
        mock_trade_repo.get_pending_trades_older_than.return_value = [cand]
        mock_ibkr.get_open_orders.return_value = [make_open_order(order_id=950)]
        mock_ibkr.get_positions.return_value = []
        # Even with a stale tracker entry past the window, a working entry
        # must clear it and never cancel.
        auto_close_service._phantom_first_seen_at[cand["id"]] = datetime.now(
            timezone.utc
        ) - timedelta(seconds=60)

        issues = await auto_close_service.run_once()

        mock_trade_repo.cancel_trade.assert_not_called()
        assert cand["id"] not in auto_close_service._phantom_first_seen_at
        assert [i for i in issues if i.kind.startswith("phantom_pending")] == []

    @pytest.mark.asyncio
    async def test_position_exists_pages_and_never_cancels(
        self, auto_close_service, mock_ibkr, mock_trade_repo
    ):
        """The no-naked-cancel invariant: if a position exists for the
        contract, the entry may have filled with a lost promotion event — the
        trade must be PAGED, never cancelled."""
        cand = make_pending_candidate(entry_oid=950)
        mock_trade_repo.get_pending_trades_older_than.return_value = [cand]
        mock_ibkr.get_open_orders.return_value = []  # entry not working
        mock_ibkr.get_positions.return_value = [
            BrokerPositionDict(ticker="MNQ", quantity=2, avg_cost=28937.0, unrealized_pnl=0)
        ]
        # Past the window — must STILL not cancel, because there's a position.
        auto_close_service._phantom_first_seen_at[cand["id"]] = datetime.now(
            timezone.utc
        ) - timedelta(seconds=60)

        issues = await auto_close_service.run_once()

        mock_trade_repo.cancel_trade.assert_not_called()
        has_pos = [i for i in issues if i.kind == "phantom_pending_has_position"]
        assert len(has_pos) == 1
        assert has_pos[0].signature == f"phantom_pending_has_position:{str(cand['id'])[:8]}"
        assert cand["id"] not in auto_close_service._phantom_first_seen_at

    @pytest.mark.asyncio
    async def test_cancelled_entry_with_unrelated_position_does_not_page(
        self, phantom_service, mock_ibkr, mock_trade_repo, mock_ibkr_orders_repo
    ):
        """The 81310e52 (2026-06-16) false positive: a manual LMT the operator
        cancelled — both entry legs Cancelled/filled 0 at IBKR — left stuck in
        status='pending', while an UNRELATED trade held the ticker position.

        Branch 2's position check is account/ticker-level, so it couldn't see
        the position wasn't ours and paged 'phantom_pending_has_position' every
        cadence. With the entry's broker truth (the durable ibkr_orders mirror)
        the reconciler proves the entry never filled → the position is some
        other trade's → reconcile the stuck row to 'cancelled' SILENTLY, no
        page."""
        cand = make_pending_candidate(entry_oid=1724)
        mock_trade_repo.get_pending_trades_older_than.return_value = [cand]
        mock_ibkr.get_open_orders.return_value = []  # cancelled → not live
        mock_ibkr.get_positions.return_value = [
            BrokerPositionDict(ticker="MNQ", quantity=2, avg_cost=30345.0, unrealized_pnl=0)
        ]
        # The prod shape: two-bracket manual LMT, both entries Cancelled.
        mock_trade_repo.get_brackets_for_trade.side_effect = None
        mock_trade_repo.get_brackets_for_trade.return_value = [
            {
                "id": uuid4(),
                "ibkr_entry_order_id": 1724,
                "ibkr_stop_order_id": 1725,
                "ibkr_tp_order_id": 1726,
            },
            {
                "id": uuid4(),
                "ibkr_entry_order_id": 1727,
                "ibkr_stop_order_id": 1728,
                "ibkr_tp_order_id": 1729,
            },
        ]
        mock_ibkr_orders_repo.get_by_order_ids.return_value = {
            1724: {"ibkr_order_id": 1724, "status": "Cancelled", "filled_qty": 0.0},
            1727: {"ibkr_order_id": 1727, "status": "Cancelled", "filled_qty": 0.0},
        }
        # Past the confirm window — branch 2 would have paged here.
        phantom_service._phantom_first_seen_at[cand["id"]] = datetime.now(timezone.utc) - timedelta(
            seconds=60
        )

        with patch(
            "services.ibkr_positions_reconciliation_service.send_push",
            new_callable=AsyncMock,
        ) as mock_push:
            issues = await phantom_service.run_once()

        assert [i for i in issues if i.kind == "phantom_pending_has_position"] == []
        # Stuck row reconciled away so it stops being a candidate next poll.
        mock_trade_repo.cancel_trade.assert_awaited_once_with(cand["id"])
        # Silent: the operator's own cancel just hadn't propagated to the DB.
        assert mock_push.call_count == 0
        assert cand["id"] not in phantom_service._phantom_first_seen_at

    @pytest.mark.asyncio
    async def test_filled_entry_with_position_still_pages(
        self, phantom_service, mock_ibkr, mock_trade_repo, mock_ibkr_orders_repo
    ):
        """Safety net preserved: when the entry actually FILLED and a position
        exists, the lost-promotion case is real — page, never cancel. The
        cancelled-entry suppression must not extend to a filled entry."""
        cand = make_pending_candidate(entry_oid=1730)
        mock_trade_repo.get_pending_trades_older_than.return_value = [cand]
        mock_ibkr.get_open_orders.return_value = []
        mock_ibkr.get_positions.return_value = [
            BrokerPositionDict(ticker="MNQ", quantity=2, avg_cost=30345.0, unrealized_pnl=0)
        ]
        mock_trade_repo.get_brackets_for_trade.side_effect = None
        mock_trade_repo.get_brackets_for_trade.return_value = [
            {
                "id": uuid4(),
                "ibkr_entry_order_id": 1730,
                "ibkr_stop_order_id": 1731,
                "ibkr_tp_order_id": 1732,
            },
        ]
        mock_ibkr_orders_repo.get_by_order_ids.return_value = {
            1730: {"ibkr_order_id": 1730, "status": "Filled", "filled_qty": 1.0},
        }
        phantom_service._phantom_first_seen_at[cand["id"]] = datetime.now(timezone.utc) - timedelta(
            seconds=60
        )

        issues = await phantom_service.run_once()

        assert len([i for i in issues if i.kind == "phantom_pending_has_position"]) == 1
        mock_trade_repo.cancel_trade.assert_not_called()

    @pytest.mark.asyncio
    async def test_position_with_no_entry_mirror_row_still_pages(
        self, phantom_service, mock_ibkr, mock_trade_repo, mock_ibkr_orders_repo
    ):
        """Conservative on absence of evidence: a position exists but the entry
        has NO mirror row, so we cannot PROVE it didn't fill (a true zombie's
        fill event could have been lost alongside its order record) → still
        page. Never silently cancel without positive proof the entry is dead."""
        cand = make_pending_candidate(entry_oid=999)
        mock_trade_repo.get_pending_trades_older_than.return_value = [cand]
        mock_ibkr.get_open_orders.return_value = []
        mock_ibkr.get_positions.return_value = [
            BrokerPositionDict(ticker="MNQ", quantity=2, avg_cost=30345.0, unrealized_pnl=0)
        ]
        mock_trade_repo.get_brackets_for_trade.side_effect = None
        mock_trade_repo.get_brackets_for_trade.return_value = [
            {
                "id": uuid4(),
                "ibkr_entry_order_id": 999,
                "ibkr_stop_order_id": None,
                "ibkr_tp_order_id": None,
            },
        ]
        mock_ibkr_orders_repo.get_by_order_ids.return_value = {}  # no broker record
        phantom_service._phantom_first_seen_at[cand["id"]] = datetime.now(timezone.utc) - timedelta(
            seconds=60
        )

        issues = await phantom_service.run_once()

        assert len([i for i in issues if i.kind == "phantom_pending_has_position"]) == 1
        mock_trade_repo.cancel_trade.assert_not_called()

    @pytest.mark.asyncio
    async def test_null_entry_oid_with_no_footprint_is_phantom(
        self, auto_close_service, mock_ibkr, mock_trade_repo
    ):
        """Placement that died before binding the oid (NULL entry_ibkr_order_id)
        with no position is a phantom too."""
        cand = make_pending_candidate(entry_oid=None)
        mock_trade_repo.get_pending_trades_older_than.return_value = [cand]
        mock_ibkr.get_open_orders.return_value = []
        mock_ibkr.get_positions.return_value = []
        auto_close_service._phantom_first_seen_at[cand["id"]] = datetime.now(
            timezone.utc
        ) - timedelta(seconds=16)

        with patch(
            "services.ibkr_positions_reconciliation_service.send_push",
            new_callable=AsyncMock,
        ):
            await auto_close_service.run_once()

        mock_trade_repo.cancel_trade.assert_awaited_once_with(cand["id"])

    @pytest.mark.asyncio
    async def test_tracker_pruned_when_trade_no_longer_candidate(
        self, auto_close_service, mock_trade_repo
    ):
        """A tracked phantom that fills (drops out of the pending-candidate set)
        must clear from the tracker so a future re-phantom restarts the
        confirm window from scratch."""
        stale_id = uuid4()
        auto_close_service._phantom_first_seen_at[stale_id] = datetime.now(
            timezone.utc
        ) - timedelta(seconds=5)
        mock_trade_repo.get_pending_trades_older_than.return_value = []

        await auto_close_service.run_once()

        assert stale_id not in auto_close_service._phantom_first_seen_at


class TestQuantityOverbooked:
    """Backstop for a missed partial bracket-entry rejection: an OPEN trade
    carrying a bracket whose entry is terminal-unfilled at IBKR must have that
    phantom quantity dropped (incident a2ecf700). Idempotent — only un-abandoned
    dead brackets get dropped."""

    @pytest.mark.asyncio
    async def test_dead_entry_bracket_is_abandoned(
        self, phantom_service, mock_trade_repo, mock_ibkr_orders_repo
    ):
        trade_id = uuid4()
        trade = make_trade(trade_id=trade_id, status="open", quantity=2)
        live_bracket = {"id": uuid4(), "ibkr_entry_order_id": 1801, "entry_abandoned_at": None}
        dead_bracket = {"id": uuid4(), "ibkr_entry_order_id": 1804, "entry_abandoned_at": None}
        mock_ibkr_orders_repo.get_by_order_ids.return_value = {
            1801: {"ibkr_order_id": 1801, "status": "Filled", "filled_qty": 1.0},
            1804: {"ibkr_order_id": 1804, "status": "Inactive", "filled_qty": 0.0},
        }
        mock_trade_repo.abandon_bracket_entry = AsyncMock(return_value=1)

        await phantom_service._check_quantity_overbooked(
            [trade], {trade_id: [live_bracket, dead_bracket]}
        )

        mock_trade_repo.abandon_bracket_entry.assert_awaited_once_with(trade_id, dead_bracket["id"])

    @pytest.mark.asyncio
    async def test_filled_and_already_abandoned_brackets_are_left_alone(
        self, phantom_service, mock_trade_repo, mock_ibkr_orders_repo
    ):
        trade_id = uuid4()
        trade = make_trade(trade_id=trade_id, status="open", quantity=2)
        filled = {"id": uuid4(), "ibkr_entry_order_id": 1810, "entry_abandoned_at": None}
        already = {
            "id": uuid4(),
            "ibkr_entry_order_id": 1813,
            "entry_abandoned_at": datetime.now(timezone.utc),
        }
        mock_ibkr_orders_repo.get_by_order_ids.return_value = {
            1810: {"ibkr_order_id": 1810, "status": "Filled", "filled_qty": 1.0},
        }
        mock_trade_repo.abandon_bracket_entry = AsyncMock(return_value=None)

        await phantom_service._check_quantity_overbooked([trade], {trade_id: [filled, already]})

        mock_trade_repo.abandon_bracket_entry.assert_not_awaited()
