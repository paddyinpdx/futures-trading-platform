"""Contract tests — ``get_open_trades_by_ticker`` populates ``derived_bracket_state``.

This is the test that would have caught the 2026-05-26 trade ``5cfce2cc``
naked-position incident before it shipped.

Background
----------
``_exit_orchestration.evaluate_trade`` reads
``trade.get("derived_bracket_state")`` to gate the Keryx-side stop-loss
check: when the bracket is in an IBKR-owned state (open / awaiting_entry
/ modifying / closing), the SL check is blocked so it doesn't fire a
Path-3 MKT exit that races IBKR's bracket STP.

Migration 145 dropped the stored ``trades.bracket_state`` column; the
intended replacement was a LATERAL derivation inside
``get_open_trades_by_ticker``. From the time migration 145 landed until
this incident, **that LATERAL was missing** — the production query
returned trade rows with no ``derived_bracket_state`` key at all, so the
gate evaluated to ``False`` for every live trade. The
``_exit_orchestration`` unit tests at
``test_exit_orchestration_brackets_gate.py`` continued to pass because
they pin the field by setting it directly in their fixtures, never
exercising the production data path.

These tests pin the contract that the *production* query produces the
field. If they go red, the gate is dead again — fix the LATERAL.
"""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest

from repositories.trades import TradeRepository


async def _insert_open_trade_with_brackets(
    db,
    *,
    ticker: str = "MNQ",
    quantity: int = 2,
    entry_oids: tuple[int, int] = (10_001, 10_002),
    sl_oids: tuple[int, int] = (10_003, 10_004),
    sl_status: str = "Submitted",
    entry_status: str = "Filled",
):
    """Insert a status='open' trade with two parallel brackets, each
    carrying an entry leg and an SL leg, plus the corresponding
    ``ibkr_orders`` rows. The combination of (entry Filled + SL alive)
    is what makes the LATERAL classify the trade as broker-owned.
    """
    trade_id = uuid4()
    await db.execute(
        """
        INSERT INTO keryx_trades (
            id, ticker, direction, entry_price, trading_account,
            status, opened_at, exit_settings,
            remaining_quantity, initial_quantity
        ) VALUES (
            $1, $2, 'long', 6000.00, 'Test',
            'open', NOW(), '{"stop_loss": {"price": 5990.00}}'::jsonb,
            $3, $3
        )
        """,
        trade_id,
        ticker,
        quantity,
    )
    for bracket_idx in range(2):
        bracket_row = await db.fetchrow(
            "INSERT INTO keryx_brackets (trade_id, tp_rank, quantity) "
            "VALUES ($1, $2, 1) RETURNING id",
            trade_id,
            bracket_idx + 1,
        )
        bracket_id = bracket_row["id"]
        entry_oid = entry_oids[bracket_idx]
        sl_oid = sl_oids[bracket_idx]
        await db.execute(
            "INSERT INTO keryx_orders ("
            "  trade_id, bracket_id, order_role, order_type,"
            "  intended_price, intended_quantity, tif, ibkr_order_id"
            ") VALUES ($1, $2, 'entry', 'MKT', NULL, 1, 'GTC', $3)",
            trade_id,
            bracket_id,
            entry_oid,
        )
        await db.execute(
            "INSERT INTO keryx_orders ("
            "  trade_id, bracket_id, order_role, order_type,"
            "  intended_price, intended_quantity, tif, ibkr_order_id"
            ") VALUES ($1, $2, 'stop_loss', 'STP', 5990.00, 1, 'GTC', $3)",
            trade_id,
            bracket_id,
            sl_oid,
        )
        # ibkr_orders: entry Filled, SL alive (or not, depending on
        # parametrization). These mirror what IBKREventService would
        # write on order-status events.
        for oid, action, otype, status in (
            (entry_oid, "BUY", "MKT", entry_status),
            (sl_oid, "SELL", "STP", sl_status),
        ):
            await db.execute(
                "INSERT INTO ibkr_orders ("
                "  ibkr_perm_id, ibkr_order_id, keryx_trade_id, ticker,"
                "  action, order_type, quantity, status, filled_qty,"
                "  remaining_qty, submitted_at, last_status_at"
                ") VALUES ($1, $2, $3, $4, $5, $6, 1, $7, $8, $9, NOW(), NOW())",
                oid * 100,  # perm_id distinct from order_id
                oid,
                trade_id,
                ticker,
                action,
                otype,
                status,
                Decimal("1") if status == "Filled" else Decimal("0"),
                Decimal("0") if status == "Filled" else Decimal("1"),
            )
    return trade_id


class TestDerivedBracketStateContract:
    """Pin the LATERALs in ``get_open_trades_by_ticker``:

    * ``derived_bracket_state`` — backs ``_exit_orchestration``'s SL gate
      so Keryx doesn't fire Path-3 MKT exits when IBKR's bracket SL is
      armed (the 2026-05-26 trade ``5cfce2cc`` incident).
    * ``sl_display`` — backs the dashboard's SL panel; must surface the
      *broker-alive* leg after a partial close, not the older terminal
      one (the 2026-05-27 trade ``bf2452b0`` incident).
    """

    @pytest.mark.asyncio
    async def test_live_broker_sl_yields_open_state(self, db):
        """Entry Filled + SL Submitted at the broker → 'open'.

        This is the case yesterday's trade ``5cfce2cc`` was in when the
        gate failed. The repo query MUST return a value that membership-
        tests true in
        ``bracket_controller.KERYX_PRICE_EXIT_BLOCKED_STATES``
        ({open, awaiting_entry, modifying, closing}), otherwise the
        Keryx SL check fires and races IBKR's STP.
        """
        await _insert_open_trade_with_brackets(db, ticker="MNQ")
        repo = TradeRepository(db)
        trades = await repo.get_open_trades_by_ticker(ticker="MNQ")
        assert len(trades) == 1
        # The exact value can be any string in KERYX_PRICE_EXIT_BLOCKED_STATES,
        # but the production simplification returns 'open' for any
        # broker-owned bracket. Pin both the membership AND the value so
        # a regression that silently shifts the vocabulary is caught.
        from services.trading.bracket_controller import KERYX_PRICE_EXIT_BLOCKED_STATES

        assert trades[0]["derived_bracket_state"] in KERYX_PRICE_EXIT_BLOCKED_STATES
        assert trades[0]["derived_bracket_state"] == "open"

    @pytest.mark.asyncio
    async def test_cancelled_sl_yields_not_blocked(self, db):
        """When all bracket children are terminal (Cancelled), the
        broker has no live protection — the Keryx SL is the operator's
        safety net and the gate must NOT block."""
        await _insert_open_trade_with_brackets(db, ticker="MES", sl_status="Cancelled")
        repo = TradeRepository(db)
        trades = await repo.get_open_trades_by_ticker(ticker="MES")
        assert len(trades) == 1
        from services.trading.bracket_controller import KERYX_PRICE_EXIT_BLOCKED_STATES

        assert trades[0]["derived_bracket_state"] not in KERYX_PRICE_EXIT_BLOCKED_STATES

    @pytest.mark.asyncio
    async def test_pending_modify_yields_blocked(self, db):
        """A leg with ``pending_since`` set indicates a modify in flight
        — bracket state is 'modifying', which IS broker-owned."""
        trade_id = await _insert_open_trade_with_brackets(db, ticker="ES")
        await db.execute(
            "UPDATE keryx_orders SET pending_since = NOW() "
            "WHERE trade_id = $1 AND order_role = 'stop_loss'",
            trade_id,
        )
        repo = TradeRepository(db)
        trades = await repo.get_open_trades_by_ticker(ticker="ES")
        assert len(trades) == 1
        from services.trading.bracket_controller import KERYX_PRICE_EXIT_BLOCKED_STATES

        assert trades[0]["derived_bracket_state"] in KERYX_PRICE_EXIT_BLOCKED_STATES

    @pytest.mark.asyncio
    async def test_sl_display_prefers_broker_alive_leg(self, db):
        """After a partial close, one bracket's SL is terminal (sibling-OCO
        on its TP fill) and the other's is still alive — possibly with an
        operator IBKR-mobile edit. The dashboard's SL panel must surface
        the *alive* leg's price, NOT the older terminal one.

        Repro: 2026-05-27 trade bf2452b0. Bracket 1's TP filled at
        07:25:55 PT, auto-cancelling its SL at $30006. Operator widened
        bracket 2's SL to $30067.50 via mobile at 07:47:41 PT. The SL
        LATERAL had `ORDER BY ko.created_at ASC LIMIT 1` and returned
        bracket 1's stale, cancelled $30006 — a 62.5-point understatement
        of the operator's actual risk exposure on the live position.
        """
        await _insert_open_trade_with_brackets(
            db,
            ticker="MNQ",
            sl_status="Submitted",  # placeholder; we override per-leg below
        )
        # Override the SL legs by bracket: bracket 1's SL → Cancelled at
        # $30006, bracket 2's SL → PreSubmitted at the operator-edited
        # $30067.50. Match by ibkr_order_id from the seed values.
        await db.execute(
            "UPDATE ibkr_orders SET status='Cancelled', aux_price=30006.00 "
            "WHERE ibkr_order_id=10003"
        )
        await db.execute(
            "UPDATE ibkr_orders SET status='PreSubmitted', aux_price=30067.50 "
            "WHERE ibkr_order_id=10004"
        )
        await db.execute(
            "UPDATE keryx_orders SET intended_price=30006.00 WHERE ibkr_order_id=10003"
        )
        # The operator-edited bracket 2 SL: intended is whatever Keryx
        # last asked for (here we keep the original), broker carries the
        # mobile-edited 30067.50. from_ibkr must fire.
        await db.execute(
            "UPDATE keryx_orders SET intended_price=30060.00 WHERE ibkr_order_id=10004"
        )
        repo = TradeRepository(db)
        trades = await repo.get_open_trades_by_ticker(ticker="MNQ")
        assert len(trades) == 1
        # The SL LATERAL must pick bracket 2 (alive, PreSubmitted) over
        # bracket 1 (Cancelled), even though bracket 1 is older.
        assert float(trades[0]["sl_broker_aux_price"]) == 30067.50, (
            f"SL display must prefer the broker-alive leg; got "
            f"{trades[0]['sl_broker_aux_price']} — that's the cancelled "
            f"bracket-1 leg, the bug the 2026-05-27 bf2452b0 incident exposed."
        )
        assert trades[0]["sl_from_ibkr"] is True, (
            "Mobile-edited SL on the alive bracket must surface the from_ibkr divergence flag."
        )

    @pytest.mark.asyncio
    async def test_sl_display_falls_back_when_no_alive_legs(self, db):
        """Terminal trades have ALL bracket SLs cancelled (sibling-OCO on
        TP fills, or operator cancel). With no alive legs to prefer, the
        LATERAL falls back to oldest by created_at — the documented
        terminal-window behavior."""
        await _insert_open_trade_with_brackets(db, ticker="NQ", sl_status="Cancelled")
        # Different aux prices on the two cancelled legs; the older one
        # (bracket 1) should win by created_at fallback.
        await db.execute("UPDATE ibkr_orders SET aux_price=5990.00 WHERE ibkr_order_id=10003")
        await db.execute("UPDATE ibkr_orders SET aux_price=5995.00 WHERE ibkr_order_id=10004")
        repo = TradeRepository(db)
        trades = await repo.get_open_trades_by_ticker(ticker="NQ")
        assert len(trades) == 1
        assert float(trades[0]["sl_broker_aux_price"]) == 5990.00, (
            f"With no alive legs the LATERAL falls back to created_at ASC; "
            f"got {trades[0]['sl_broker_aux_price']}"
        )

    @pytest.mark.asyncio
    async def test_exit_leg_present_yields_blocked(self, db):
        """An ``exit`` keryx_orders row whose ibkr_orders status is
        non-terminal indicates a Path-3 MKT exit in flight — bracket
        state is 'closing', broker-owned. Concurrent price-tick SL
        evaluation must not double-fire."""
        trade_id = await _insert_open_trade_with_brackets(db, ticker="NQ")
        # Inject a Path-3 exit leg in flight.
        bracket = await db.fetchrow(
            "SELECT id FROM keryx_brackets WHERE trade_id = $1 LIMIT 1", trade_id
        )
        await db.execute(
            "INSERT INTO keryx_orders ("
            "  trade_id, bracket_id, order_role, order_type,"
            "  intended_quantity, tif, ibkr_order_id, exit_reason"
            ") VALUES ($1, $2, 'exit', 'MKT', 2, 'GTC', 99_999, 'manual')",
            trade_id,
            bracket["id"],
        )
        await db.execute(
            "INSERT INTO ibkr_orders ("
            "  ibkr_perm_id, ibkr_order_id, keryx_trade_id, ticker,"
            "  action, order_type, quantity, status, filled_qty,"
            "  remaining_qty, submitted_at, last_status_at"
            ") VALUES (9_999_999, 99_999, $1, 'NQ', 'SELL', 'MKT', 2,"
            "  'Submitted', 0, 2, NOW(), NOW())",
            trade_id,
        )
        repo = TradeRepository(db)
        trades = await repo.get_open_trades_by_ticker(ticker="NQ")
        assert len(trades) == 1
        from services.trading.bracket_controller import KERYX_PRICE_EXIT_BLOCKED_STATES

        assert trades[0]["derived_bracket_state"] in KERYX_PRICE_EXIT_BLOCKED_STATES
