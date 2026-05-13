"""
IBKR Trade Executions Repository

Stores and queries IBKR fill/execution data.
"""

from datetime import date, datetime
from typing import Optional, cast
from uuid import UUID

from domain.types import OpenPositionFillDict, TradeExecutionIBKRInput, TradeExecutionIBKRRow
from utils.time import session_range_utc

from .base import BaseRepository


class BrokerDailyPnlResult:
    """Result of a daily P&L query."""

    __slots__ = ("realized_pnl", "commission", "net_pnl", "points", "unlinked_fill_count")

    def __init__(
        self,
        realized_pnl: float,
        commission: float,
        net_pnl: float,
        points: float,
        unlinked_fill_count: int,
    ) -> None:
        self.realized_pnl = realized_pnl
        self.commission = commission
        self.net_pnl = net_pnl
        self.points = points
        self.unlinked_fill_count = unlinked_fill_count


class TradeExecutionIBKRRepository(BaseRepository):
    """Repository for IBKR trade execution/fill records."""

    async def exists(self, exec_id: str) -> bool:
        """Check if an execution with this exec_id already exists."""
        row = await self.fetchrow(
            "SELECT 1 FROM trade_executions_ibkr WHERE exec_id = $1",
            exec_id,
        )
        return row is not None

    async def upsert(self, data: TradeExecutionIBKRInput) -> Optional[UUID]:
        """
        Insert or update an execution record.

        Uses exec_id as dedup key. On conflict, updates commission fields
        (which arrive asynchronously via CommissionReport).

        Returns:
            UUID of the upserted row, or None on failure.
        """
        row = await self.fetchrow(
            """
            INSERT INTO trade_executions_ibkr (
                trade_id, exec_id, order_id, perm_id, acct_number,
                ticker, side, quantity, price, avg_price, cum_qty,
                exchange, order_ref, client_id, commission, commission_currency,
                realized_pnl, executed_at, contract_ticker
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8, $9, $10, $11,
                $12, $13, $14, $15, $16,
                $17, $18, $19
            )
            ON CONFLICT (exec_id) DO UPDATE SET
                commission = COALESCE(EXCLUDED.commission, trade_executions_ibkr.commission),
                commission_currency = COALESCE(EXCLUDED.commission_currency, trade_executions_ibkr.commission_currency),
                realized_pnl = COALESCE(EXCLUDED.realized_pnl, trade_executions_ibkr.realized_pnl),
                trade_id = COALESCE(EXCLUDED.trade_id, trade_executions_ibkr.trade_id),
                client_id = COALESCE(EXCLUDED.client_id, trade_executions_ibkr.client_id)
            RETURNING id
            """,
            data.get("trade_id"),
            data["exec_id"],
            data["order_id"],
            data["perm_id"],
            data["acct_number"],
            data["ticker"],
            data["side"],
            data["quantity"],
            data["price"],
            data["avg_price"],
            data["cum_qty"],
            data["exchange"],
            data.get("order_ref"),
            data.get("client_id"),
            data.get("commission"),
            data.get("commission_currency"),
            data.get("realized_pnl"),
            data["executed_at"],
            data.get("contract_ticker"),
        )
        return row["id"] if row else None

    async def update_commission(
        self,
        exec_id: str,
        commission: float,
        commission_currency: str,
        realized_pnl: Optional[float],
    ) -> bool:
        """
        Update commission fields for an execution (arrives async via CommissionReport).

        Returns:
            True if a row was updated.
        """
        result = await self.execute(
            """
            UPDATE trade_executions_ibkr
            SET commission = $2, commission_currency = $3, realized_pnl = $4
            WHERE exec_id = $1
            """,
            exec_id,
            commission,
            commission_currency,
            realized_pnl,
        )
        return result.endswith("1")

    async def link_orphaned_fills(
        self, trade_id: UUID, order_ids: list[int], since: datetime
    ) -> int:
        """
        Link orphaned fills (trade_id IS NULL) to a trade by order_id.

        Uses a time filter (executed_at >= since) to avoid matching fills from
        previous IBKR sessions that reused the same order IDs.

        Returns:
            Number of fills linked.
        """
        if not order_ids:
            return 0
        result = await self.execute(
            """
            UPDATE trade_executions_ibkr
            SET trade_id = $1
            WHERE trade_id IS NULL
              AND order_id = ANY($2)
              AND executed_at >= $3
            """,
            trade_id,
            order_ids,
            since,
        )
        count = int(result.split()[-1])
        return count

    async def get_attributable_close_fills(
        self,
        *,
        trade_id: UUID,
        contract_ticker: Optional[str],
        ticker: str,
        direction: str,
        since: datetime,
    ) -> list[TradeExecutionIBKRRow]:
        """Find close-side fills that the reconciler should claim for ``trade_id``.

        Returns fills that are EITHER unattributed (``trade_id IS NULL``) OR
        already eagerly attributed to this trade by ``IBKRExecutionService.
        _resolve_trade_id_from_fill``. The two-source union is what lets the
        eager-attribution path pre-link manual TWS exits without breaking the
        reconciler's auto-close-on-flat sweep.

        Filters:
        - matches contract_ticker if provided, else ticker
        - opposite side (long trade closes via SLD, short closes via BOT)
        - executed_at >= since (typically the trade's opened_at)
        - client_id != 1 OR client_id IS NULL (manual or pre-migration historical)

        client_id filter rationale: Keryx-issued fills carry client_id=1 (after
        migration 141). Manual orders from TWS / IBKR Mobile come through with
        client_id=0. NULL is treated as candidate for rows captured before that.
        """
        opening_side = "BOT" if direction in ("long", "bullish") else "SLD"
        closing_side = "SLD" if opening_side == "BOT" else "BOT"

        rows = await self.fetch(
            """
            SELECT id, trade_id, exec_id, order_id, perm_id, acct_number,
                   ticker, side, quantity, price, avg_price, cum_qty,
                   exchange, order_ref, client_id, commission, commission_currency,
                   realized_pnl, executed_at, created_at
            FROM trade_executions_ibkr
            WHERE (trade_id IS NULL OR trade_id = $1)
              AND (contract_ticker = $2 OR ($2 IS NULL AND ticker = $3))
              AND side = $4
              AND executed_at >= $5
              AND (client_id IS NULL OR client_id <> 1)
            ORDER BY executed_at ASC
            """,
            trade_id,
            contract_ticker,
            ticker,
            closing_side,
            since,
        )
        return cast(list[TradeExecutionIBKRRow], rows)

    async def find_unreflected_bracket_fills(
        self,
        trade_id: Optional[UUID] = None,
        *,
        min_age_seconds: Optional[int] = None,
    ) -> list[TradeExecutionIBKRRow]:
        """Find bracket-child fills whose owning bracket hasn't transitioned
        to a terminal state yet.

        Two call shapes:

        1. ``trade_id=<uuid>`` (no min_age) — scoped to one trade. Used by
           the position guard (``TradeService._guard_close_against_ibkr_position``)
           as a defense-in-depth check: when handle_sl_fill / handle_tp_fill is
           in flight (atomic decrement done, bracket CAS not yet), a concurrent
           Keryx-initiated close path would otherwise race and over-close. By
           querying our own ledger rather than IBKR's portfolio (which lags
           order events by ms), we close the IBKR-cache-lag race window
           structurally.

        2. ``trade_id=None, min_age_seconds=N`` — cross-trade scan. Used by
           ``IBKRPositionsReconciliationService._check_ghost_bracket_fills`` to recover
           fills the per-bracket handler missed (process restart, callback
           unwired, dropped event). Filters to trades still ``status='open'``
           since closed-trade fills are post-finalize slippage reconciliation,
           not naked-position risk.

        At least one of ``trade_id`` / ``min_age_seconds`` must be supplied.

        A fill is "unreflected" if:
        - Its order_id matches a stop_order_id or tp_order_id of one of the
          owning trade's brackets
        - The owning bracket is NOT in TERMINAL_STATES

        Entry-leg (parent) fills are NOT included — those don't close the
        position.
        """
        if trade_id is None and min_age_seconds is None:
            raise ValueError("find_unreflected_bracket_fills requires trade_id or min_age_seconds")

        # Resolve TERMINAL_STATES at call time to avoid an import cycle
        # (services.trading.bracket_controller imports from this repo
        # transitively via TradeRepository).
        from services.trading.bracket_controller import TERMINAL_STATES

        clauses = [
            "b.bracket_state <> ALL($1::text[])",
        ]
        args: list[object] = [list(TERMINAL_STATES)]
        joins = [
            "JOIN trade_brackets b ON b.trade_id = e.trade_id "
            "AND (b.stop_order_id = e.order_id::text OR b.tp_order_id = e.order_id::text)"
        ]
        if trade_id is not None:
            clauses.append(f"e.trade_id = ${len(args) + 1}")
            args.append(trade_id)
        if min_age_seconds is not None:
            clauses.append(f"e.executed_at < NOW() - (${len(args) + 1}::int * INTERVAL '1 second')")
            args.append(min_age_seconds)
            # Cross-trade scan: only act on still-open trades. Already-closed
            # trades are slippage reconciliation, not naked-position risk.
            joins.append("JOIN trades t ON t.id = e.trade_id")
            clauses.append("e.trade_id IS NOT NULL")
            clauses.append("t.status = 'open'")

        sql = f"""
            SELECT e.id, e.trade_id, e.exec_id, e.order_id, e.perm_id, e.acct_number,
                   e.ticker, e.side, e.quantity, e.price, e.avg_price, e.cum_qty,
                   e.exchange, e.order_ref, e.client_id, e.commission, e.commission_currency,
                   e.realized_pnl, e.executed_at, e.created_at
            FROM trade_executions_ibkr e
            {" ".join(joins)}
            WHERE {" AND ".join(clauses)}
            ORDER BY e.executed_at ASC
        """
        rows = await self.fetch(sql, *args)
        return cast(list[TradeExecutionIBKRRow], rows)

    async def find_stale_unreflected_bracket_fills(
        self, *, min_age_seconds: int = 30
    ) -> list[TradeExecutionIBKRRow]:
        """Backwards-compat alias for the cross-trade scan shape of
        ``find_unreflected_bracket_fills``. Used by IBKRPositionsReconciliationService.
        """
        return await self.find_unreflected_bracket_fills(min_age_seconds=min_age_seconds)

    async def has_fill_for_order_id(self, order_id: int) -> bool:
        """Return True iff any execution row exists for `order_id`.

        Used by the LMT first-fill-wins path as a race-proof check before
        cancelling a sibling parent: if the sibling already has a fill
        recorded in our ledger, its `on_entry_fill` is in flight (or just
        completed) and we MUST NOT cancel. Bracket-state-based checks
        race against the CAS-to-'open' write; this fill-existence check
        is deterministic once the upsert lands.
        """
        row = await self.fetchrow(
            "SELECT 1 FROM trade_executions_ibkr WHERE order_id = $1 LIMIT 1",
            int(order_id),
        )
        return row is not None

    async def attribute_fills_to_trade(self, trade_id: UUID, fill_ids: list[UUID]) -> int:
        """Claim fills for a trade by setting trade_id; idempotent for already-
        attributed-to-this-trade rows.

        Atomic at write time: only claims rows that are still unattributed
        OR already claimed by this same trade. A row attributed to a
        DIFFERENT trade is never overwritten — that's a hard race and the
        caller will see ``returned < requested`` and bail.

        Returns: number of fills now attributed to this trade (sum of
        newly-claimed and already-claimed-correctly).
        """
        if not fill_ids:
            return 0
        row = await self.fetchrow(
            """
            WITH updated AS (
                UPDATE trade_executions_ibkr
                SET trade_id = $1
                WHERE id = ANY($2)
                  AND (trade_id IS NULL OR trade_id = $1)
                RETURNING id
            )
            SELECT COUNT(*)::int AS attributed FROM updated
            """,
            trade_id,
            fill_ids,
        )
        return int(row["attributed"]) if row else 0

    async def get_by_trade_id(self, trade_id: UUID) -> list[TradeExecutionIBKRRow]:
        """Get all executions for a trade, ordered by executed_at."""
        rows = await self.fetch(
            """
            SELECT id, trade_id, exec_id, order_id, perm_id, acct_number,
                   ticker, side, quantity, price, avg_price, cum_qty,
                   exchange, order_ref, client_id, commission, commission_currency,
                   realized_pnl, executed_at, created_at
            FROM trade_executions_ibkr
            WHERE trade_id = $1
            ORDER BY executed_at ASC
            """,
            trade_id,
        )
        return cast(list[TradeExecutionIBKRRow], rows)

    async def get_by_date(self, target_date: date) -> list[TradeExecutionIBKRRow]:
        """Get all executions within `target_date`'s trading session
        (prev-day 15:00 PT → target_date 15:00 PT), all tickers.

        Session-range semantics match how trades and the dashboard's
        globalDate map fills to a trading day."""
        start_utc, end_utc = session_range_utc(target_date)
        rows = await self.fetch(
            """
            SELECT e.id, e.trade_id, e.exec_id, e.order_id, e.perm_id, e.acct_number,
                   e.ticker, e.side, e.quantity, e.price, e.avg_price, e.cum_qty,
                   e.exchange, e.order_ref, e.client_id, e.commission, e.commission_currency,
                   e.realized_pnl, e.executed_at, e.created_at,
                   t.direction AS trade_direction
            FROM trade_executions_ibkr e
            LEFT JOIN trades t ON e.trade_id = t.id
            WHERE e.executed_at >= $1 AND e.executed_at < $2
            ORDER BY e.executed_at ASC
            """,
            start_utc,
            end_utc,
        )
        return cast(list[TradeExecutionIBKRRow], rows)

    async def get_exit_fills_for_trade(
        self, trade_id: UUID, exit_order_ids: list[int]
    ) -> list[TradeExecutionIBKRRow]:
        """Fills attributed to this trade whose order_id is in the exit-orders list.

        Used by the stuck-closing reconciler (Finding C) to derive how many
        contracts have actually been closed at IBKR vs how many we expected.
        Returns the raw fill rows; caller sums quantity and computes VWAP.
        Empty list when the order didn't fill (or didn't land), or when the
        list of order ids is empty.
        """
        if not exit_order_ids:
            return []
        rows = await self.fetch(
            """
            SELECT * FROM trade_executions_ibkr
            WHERE trade_id = $1
              AND order_id = ANY($2::int[])
            ORDER BY executed_at ASC
            """,
            trade_id,
            exit_order_ids,
        )
        return cast(list[TradeExecutionIBKRRow], rows)

    async def get_order_vwap(self, order_id: int, trade_id: UUID) -> Optional[dict[str, float]]:
        """
        Compute VWAP and total quantity from fills for an IBKR order+trade.

        Scoped by trade_id to avoid VWAP corruption from IBKR Paper's
        order ID reuse across gateway restarts.

        Returns:
            Dict with 'vwap' and 'total_qty', or None if no fills found.
        """
        row = await self.fetchrow(
            "SELECT SUM(price * quantity) / NULLIF(SUM(quantity), 0) AS vwap, "
            "SUM(quantity) AS total_qty "
            "FROM trade_executions_ibkr WHERE order_id = $1 AND trade_id = $2",
            order_id,
            trade_id,
        )
        if row and row["total_qty"] and row["total_qty"] > 0:
            return {"vwap": float(row["vwap"]), "total_qty": float(row["total_qty"])}
        return None

    async def get_daily_pnl(self, target_date: date) -> BrokerDailyPnlResult:
        """Sum realized_pnl and commission for `target_date`'s trading
        session (prev-day 15:00 PT → target_date 15:00 PT), all tickers."""
        from utils.instruments import get_contract_multiplier

        start_utc, end_utc = session_range_utc(target_date)

        # Per-ticker aggregates for correct points computation across mixed tickers
        rows = await self.fetch(
            """
            SELECT ticker,
                   COALESCE(SUM(realized_pnl), 0) as realized_pnl,
                   COALESCE(SUM(commission), 0) as commission
            FROM trade_executions_ibkr
            WHERE executed_at >= $1 AND executed_at < $2
            GROUP BY ticker
            """,
            start_utc,
            end_utc,
        )
        realized = sum(float(r["realized_pnl"]) for r in rows)
        commission = sum(float(r["commission"]) for r in rows)
        points = 0.0
        for r in rows:
            net = float(r["realized_pnl"]) - float(r["commission"])
            mult = get_contract_multiplier(r["ticker"])
            points += net / mult if mult else 0.0

        unlinked = await self.fetchrow(
            """
            SELECT COUNT(*) as cnt
            FROM trade_executions_ibkr
            WHERE executed_at >= $1 AND executed_at < $2
              AND trade_id IS NULL
            """,
            start_utc,
            end_utc,
        )
        unlinked_count = int(unlinked["cnt"]) if unlinked else 0

        return BrokerDailyPnlResult(
            realized_pnl=realized,
            commission=commission,
            net_pnl=realized - commission,
            points=round(points, 2),
            unlinked_fill_count=unlinked_count,
        )

    async def get_open_trade_fills(self) -> list[OpenPositionFillDict]:
        """
        Get all IBKR fills linked to open or closing Keryx trades.

        Simple JOIN — no FIFO reconstruction. Returns fills across all tickers.
        """
        rows = await self.fetch(
            """
            SELECT e.id, e.trade_id, e.exec_id, e.order_id,
                   e.ticker, e.side, e.quantity, e.price, e.executed_at,
                   t.direction AS trade_direction,
                   t.entry_price AS trade_entry_price,
                   t.status AS trade_status
            FROM trade_executions_ibkr e
            INNER JOIN trades t ON e.trade_id = t.id
            WHERE t.status IN ('open', 'closing')
              AND t.backtest_run_id IS NULL
            ORDER BY e.executed_at ASC
            """,
        )
        return cast(list[OpenPositionFillDict], list(rows))

    async def get_fifo_position_fills(
        self, ticker: str, ibkr_net_qty: int
    ) -> list[OpenPositionFillDict]:
        """
        Reconstruct which fills make up the IBKR open position using FIFO accounting.

        Walks backward through ALL fills for a ticker, collecting opening-side fills
        and subtracting closing-side fills until the target net quantity is reached.
        Useful for reconciliation debugging when IBKR and Keryx positions disagree.

        Args:
            ticker: Keryx ticker (e.g., "MES")
            ibkr_net_qty: Current net position from IBKR (positive=long, negative=short)

        Returns:
            List of fill dicts enriched with trade context.
        """
        if ibkr_net_qty == 0:
            return []

        rows = await self.fetch(
            """
            SELECT e.id, e.trade_id, e.exec_id, e.order_id,
                   e.ticker, e.side, e.quantity, e.price, e.executed_at,
                   t.direction AS trade_direction,
                   t.entry_price AS trade_entry_price,
                   t.status AS trade_status
            FROM trade_executions_ibkr e
            LEFT JOIN trades t ON e.trade_id = t.id
            WHERE e.ticker = $1
            ORDER BY e.executed_at ASC
            """,
            ticker,
        )

        fills = list(rows)
        if not fills:
            return []

        target = abs(ibkr_net_qty)
        collected: list[OpenPositionFillDict] = []
        accumulated = 0.0

        opening_side = "BOT" if ibkr_net_qty > 0 else "SLD"
        closing_side = "SLD" if ibkr_net_qty > 0 else "BOT"

        for fill in reversed(fills):
            qty = float(fill["quantity"])
            if fill["side"] == opening_side:
                remaining_needed = target - accumulated
                if remaining_needed <= 0:
                    break
                take = min(qty, remaining_needed)
                collected.append(cast(OpenPositionFillDict, dict(fill)))
                accumulated += take
            elif fill["side"] == closing_side:
                accumulated -= qty

            if accumulated >= target:
                break

        collected.reverse()
        return collected
