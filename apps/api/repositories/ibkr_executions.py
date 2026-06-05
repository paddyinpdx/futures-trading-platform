"""
IBKR Trade Executions Repository

Stores and queries IBKR fill/execution data. IBKR-side identifier columns
carry the `ibkr_` prefix; Keryx-side linkage is `keryx_trade_id`.
"""

from datetime import date, datetime
from typing import Optional, cast
from uuid import UUID

from domain.types import (
    IbkrExecutionInput,
    IbkrExecutionRow,
    MissingBrokerPnlRow,
    OpenPositionFillDict,
)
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


class IbkrExecutionsRepository(BaseRepository):
    """Repository for IBKR trade execution/fill records."""

    async def exists(self, ibkr_exec_id: str) -> bool:
        """Check if an execution with this ibkr_exec_id already exists."""
        row = await self.fetchrow(
            "SELECT 1 FROM ibkr_executions WHERE ibkr_exec_id = $1",
            ibkr_exec_id,
        )
        return row is not None

    async def upsert(self, data: IbkrExecutionInput) -> Optional[UUID]:
        """Insert or update an execution record.

        Uses ibkr_exec_id as dedup key. On conflict, updates commission
        fields (which arrive asynchronously via CommissionReport).
        """
        row = await self.fetchrow(
            """
            INSERT INTO ibkr_executions (
                keryx_trade_id, ibkr_exec_id, ibkr_order_id, ibkr_perm_id, acct_number,
                ticker, side, quantity, price, avg_price, cum_qty,
                exchange, order_ref, client_id, commission, commission_currency,
                realized_pnl, executed_at, contract_ticker
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8, $9, $10, $11,
                $12, $13, $14, $15, $16,
                $17, $18, $19
            )
            ON CONFLICT (ibkr_exec_id) DO UPDATE SET
                commission = COALESCE(EXCLUDED.commission, ibkr_executions.commission),
                commission_currency = COALESCE(EXCLUDED.commission_currency, ibkr_executions.commission_currency),
                realized_pnl = COALESCE(EXCLUDED.realized_pnl, ibkr_executions.realized_pnl),
                keryx_trade_id = COALESCE(EXCLUDED.keryx_trade_id, ibkr_executions.keryx_trade_id),
                client_id = COALESCE(EXCLUDED.client_id, ibkr_executions.client_id)
            RETURNING id
            """,
            data.get("keryx_trade_id"),
            data["ibkr_exec_id"],
            data["ibkr_order_id"],
            data["ibkr_perm_id"],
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
        ibkr_exec_id: str,
        commission: float,
        commission_currency: str,
        realized_pnl: Optional[float],
    ) -> bool:
        """Update commission fields for an execution (arrives async via CommissionReport)."""
        result = await self.execute(
            """
            UPDATE ibkr_executions
            SET commission = $2, commission_currency = $3, realized_pnl = $4
            WHERE ibkr_exec_id = $1
            """,
            ibkr_exec_id,
            commission,
            commission_currency,
            realized_pnl,
        )
        return result.endswith("1")

    async def link_orphaned_fills(
        self, trade_id: UUID, ibkr_order_ids: list[int], since: datetime
    ) -> int:
        """Link orphaned fills (keryx_trade_id IS NULL) to a trade by ibkr_order_id.

        Uses a time filter (executed_at >= since) to avoid matching fills from
        previous IBKR sessions that reused the same order IDs.
        """
        if not ibkr_order_ids:
            return 0
        result = await self.execute(
            """
            UPDATE ibkr_executions
            SET keryx_trade_id = $1
            WHERE keryx_trade_id IS NULL
              AND ibkr_order_id = ANY($2)
              AND executed_at >= $3
            """,
            trade_id,
            ibkr_order_ids,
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
    ) -> list[IbkrExecutionRow]:
        """Find close-side fills that the reconciler should claim for ``trade_id``.

        Returns fills that are EITHER unattributed (``keryx_trade_id IS NULL``)
        OR already eagerly attributed to this trade by ``IBKREventService.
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
            SELECT id, keryx_trade_id, ibkr_exec_id, ibkr_order_id, ibkr_perm_id, acct_number,
                   ticker, side, quantity, price, avg_price, cum_qty,
                   exchange, order_ref, client_id, commission, commission_currency,
                   realized_pnl, executed_at, created_at
            FROM ibkr_executions
            WHERE (keryx_trade_id IS NULL OR keryx_trade_id = $1)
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
        return cast(list[IbkrExecutionRow], rows)

    async def find_unreflected_bracket_fills(
        self,
        trade_id: Optional[UUID] = None,
        *,
        min_age_seconds: Optional[int] = None,
    ) -> list[IbkrExecutionRow]:
        """Find bracket-child fills whose owning bracket isn't yet terminal.

        A bracket is considered terminal iff every leg's broker-side state
        is terminal (Cancelled / Filled / Inactive) — checked via the JOIN
        to keryx_orders + ibkr_orders (the leg's broker state).
        We approximate by checking that NEITHER SL nor TP currently has a
        live (Submitted/PreSubmitted) state.

        Two call shapes:
            1. ``trade_id=<uuid>`` (no min_age) — scoped to one trade.
            2. ``trade_id=None, min_age_seconds=N`` — cross-trade scan.

        At least one of ``trade_id`` / ``min_age_seconds`` must be supplied.

        A fill is "unreflected" if its ibkr_order_id matches a stop or TP
        leg of one of the owning trade's brackets and the bracket is not
        yet terminal. Entry-leg fills are NOT included.
        """
        if trade_id is None and min_age_seconds is None:
            raise ValueError("find_unreflected_bracket_fills requires trade_id or min_age_seconds")

        clauses: list[str] = []
        args: list[object] = []
        # Bracket-not-terminal predicate: there exists a still-alive leg
        # (SL or TP) at broker for the SAME bracket the fill belongs to (the
        # `ko_match` bracket `b`, bound in `joins` below). Scoping this to the
        # fill's own bracket — not the whole trade — is load-bearing: on a
        # partially-closed trade the closed bracket's already-reconciled TP fill
        # would otherwise match the SURVIVING bracket's live legs and read as
        # mid-flight forever, blocking every manual close (prod trade 89194921,
        # 2026-06-03). A fill on a fully-terminal bracket is reflected; only a
        # fill whose own bracket still has a live sibling (the cancel event not
        # yet processed) is genuinely unreflected.
        clauses.append(
            """
            EXISTS (
                SELECT 1
                FROM keryx_orders ko_alive
                JOIN ibkr_orders o ON o.ibkr_order_id = ko_alive.ibkr_order_id
                WHERE ko_alive.bracket_id = b.id
                  AND ko_alive.order_role IN ('stop_loss', 'take_profit')
                  AND o.status IN ('Submitted', 'PreSubmitted', 'PendingSubmit', 'ApiPending')
            )
            """.strip()
        )

        joins = [
            "JOIN keryx_brackets b ON b.trade_id = e.keryx_trade_id",
            "JOIN keryx_orders ko_match ON ko_match.bracket_id = b.id "
            "AND ko_match.order_role IN ('stop_loss', 'take_profit') "
            "AND ko_match.ibkr_order_id = e.ibkr_order_id",
        ]
        if trade_id is not None:
            clauses.append(f"e.keryx_trade_id = ${len(args) + 1}")
            args.append(trade_id)
        if min_age_seconds is not None:
            clauses.append(f"e.executed_at < NOW() - (${len(args) + 1}::int * INTERVAL '1 second')")
            args.append(min_age_seconds)
            joins.append("JOIN keryx_trades t ON t.id = e.keryx_trade_id")
            clauses.append("e.keryx_trade_id IS NOT NULL")
            clauses.append("t.status = 'open'")

        sql = f"""
            SELECT e.id, e.keryx_trade_id, e.ibkr_exec_id, e.ibkr_order_id, e.ibkr_perm_id, e.acct_number,
                   e.ticker, e.side, e.quantity, e.price, e.avg_price, e.cum_qty,
                   e.exchange, e.order_ref, e.client_id, e.commission, e.commission_currency,
                   e.realized_pnl, e.executed_at, e.created_at
            FROM ibkr_executions e
            {" ".join(joins)}
            WHERE {" AND ".join(clauses)}
            ORDER BY e.executed_at ASC
        """
        rows = await self.fetch(sql, *args)
        return cast(list[IbkrExecutionRow], rows)

    async def find_stale_unreflected_bracket_fills(
        self, *, min_age_seconds: int = 30
    ) -> list[IbkrExecutionRow]:
        """Backwards-compat alias for the cross-trade scan shape of
        ``find_unreflected_bracket_fills``. Used by IBKRPositionsReconciliationService.
        """
        return await self.find_unreflected_bracket_fills(min_age_seconds=min_age_seconds)

    async def has_fill_for_order_id(self, ibkr_order_id: int) -> bool:
        """Return True iff any execution row exists for `ibkr_order_id`.

        Used by the LMT first-fill-wins path as a race-proof check before
        cancelling a sibling parent: if the sibling already has a fill
        recorded in our ledger, its `on_entry_fill` is in flight (or just
        completed) and we MUST NOT cancel. Bracket-state-based checks
        race against the CAS-to-'open' write; this fill-existence check
        is deterministic once the upsert lands.
        """
        row = await self.fetchrow(
            "SELECT 1 FROM ibkr_executions WHERE ibkr_order_id = $1 LIMIT 1",
            int(ibkr_order_id),
        )
        return row is not None

    async def attribute_fills_to_trade(self, trade_id: UUID, fill_ids: list[UUID]) -> int:
        """Claim fills for a trade by setting keryx_trade_id; idempotent for already-
        attributed-to-this-trade rows.

        Atomic at write time: only claims rows that are still unattributed
        OR already claimed by this same trade. A row attributed to a
        DIFFERENT trade is never overwritten — that's a hard race and the
        caller will see ``returned < requested`` and bail.
        """
        if not fill_ids:
            return 0
        row = await self.fetchrow(
            """
            WITH updated AS (
                UPDATE ibkr_executions
                SET keryx_trade_id = $1
                WHERE id = ANY($2)
                  AND (keryx_trade_id IS NULL OR keryx_trade_id = $1)
                RETURNING id
            )
            SELECT COUNT(*)::int AS attributed FROM updated
            """,
            trade_id,
            fill_ids,
        )
        return int(row["attributed"]) if row else 0

    async def get_by_trade_id(self, trade_id: UUID) -> list[IbkrExecutionRow]:
        """Get all executions for a trade, ordered by executed_at."""
        rows = await self.fetch(
            """
            SELECT id, keryx_trade_id, ibkr_exec_id, ibkr_order_id, ibkr_perm_id, acct_number,
                   ticker, side, quantity, price, avg_price, cum_qty,
                   exchange, order_ref, client_id, commission, commission_currency,
                   realized_pnl, executed_at, created_at
            FROM ibkr_executions
            WHERE keryx_trade_id = $1
            ORDER BY executed_at ASC
            """,
            trade_id,
        )
        return cast(list[IbkrExecutionRow], rows)

    async def get_by_date(self, target_date: date) -> list[IbkrExecutionRow]:
        """Get all executions within `target_date`'s trading session
        (prev-day 15:00 PT → target_date 15:00 PT), all tickers.
        """
        start_utc, end_utc = session_range_utc(target_date)
        rows = await self.fetch(
            """
            SELECT e.id, e.keryx_trade_id, e.ibkr_exec_id, e.ibkr_order_id, e.ibkr_perm_id, e.acct_number,
                   e.ticker, e.side, e.quantity, e.price, e.avg_price, e.cum_qty,
                   e.exchange, e.order_ref, e.client_id, e.commission, e.commission_currency,
                   e.realized_pnl, e.executed_at, e.created_at,
                   t.direction AS trade_direction
            FROM ibkr_executions e
            LEFT JOIN keryx_trades t ON e.keryx_trade_id = t.id
            WHERE e.executed_at >= $1 AND e.executed_at < $2
            ORDER BY e.executed_at ASC
            """,
            start_utc,
            end_utc,
        )
        return cast(list[IbkrExecutionRow], rows)

    async def get_exit_fills_for_trade(
        self, trade_id: UUID, ibkr_order_ids: list[int]
    ) -> list[IbkrExecutionRow]:
        """Fills attributed to this trade whose ibkr_order_id is in the exit-orders list."""
        if not ibkr_order_ids:
            return []
        rows = await self.fetch(
            """
            SELECT * FROM ibkr_executions
            WHERE keryx_trade_id = $1
              AND ibkr_order_id = ANY($2::bigint[])
            ORDER BY executed_at ASC
            """,
            trade_id,
            ibkr_order_ids,
        )
        return cast(list[IbkrExecutionRow], rows)

    async def get_order_vwap(
        self, ibkr_order_id: int, trade_id: UUID
    ) -> Optional[dict[str, float]]:
        """Compute VWAP and total quantity from fills for an IBKR order+trade.

        Scoped by trade_id to avoid VWAP corruption from IBKR Paper's
        order ID reuse across gateway restarts.
        """
        row = await self.fetchrow(
            "SELECT SUM(price * quantity) / NULLIF(SUM(quantity), 0) AS vwap, "
            "SUM(quantity) AS total_qty "
            "FROM ibkr_executions WHERE ibkr_order_id = $1 AND keryx_trade_id = $2",
            ibkr_order_id,
            trade_id,
        )
        if row and row["total_qty"] and row["total_qty"] > 0:
            return {"vwap": float(row["vwap"]), "total_qty": float(row["total_qty"])}
        return None

    async def get_realized_pnl_for_trade(self, trade_id: UUID) -> tuple[float | None, int]:
        """Return (realized_pnl_dollars, fill_count) for a trade.

        ``realized_pnl`` is async-populated via IBKR's CommissionReport (seconds
        after the fill). Returns ``(None, 0)`` when no fills are attributed yet;
        ``(None, N)`` when broker truth is incomplete — either the reports
        haven't landed (all realized NULL) or a *closing* fill is missing its
        commission, the dropped-report signal whose lost realized slice would
        understate the SUM (cc593d7c, 2026-06-04); ``(float, N)`` when broker
        truth is fully resolved. Callers use ``None`` to fall back to derived
        P&L. The closing-side check mirrors the ``ibkr_pnl_incomplete`` flag in
        the read-model LATERAL so every broker-truth surface agrees.
        """
        row = await self.fetchrow(
            """
            SELECT
                SUM(ie.realized_pnl) AS realized_pnl_dollars,
                COUNT(*) AS fill_count,
                bool_or(
                    ie.side = CASE
                        WHEN t.direction IN ('short', 'bearish') THEN 'BOT'
                        ELSE 'SLD'
                    END
                    AND (ie.commission IS NULL OR ie.commission = 0)
                ) AS pnl_incomplete
            FROM ibkr_executions ie
            JOIN keryx_trades t ON t.id = ie.keryx_trade_id
            WHERE ie.keryx_trade_id = $1
            """,
            trade_id,
        )
        if row is None:
            return (None, 0)
        realized = row["realized_pnl_dollars"]
        count = int(row["fill_count"] or 0)
        if realized is None or row["pnl_incomplete"]:
            return (None, count)
        return (float(realized), count)

    async def find_closed_trades_missing_broker_pnl(
        self,
        *,
        grace_minutes: int,
        lookback_hours: int,
        min_abs_points: float,
    ) -> list[MissingBrokerPnlRow]:
        """Find closed live trades that look like a dropped CommissionReport.

        Fingerprint: a *closing* fill carries no commission (NULL or 0). Every
        real fill is charged commission, so a missing one means its
        CommissionReport never arrived — and the realized_pnl riding on it is
        lost, biasing the broker-truth SUM downward. Keying on the closing side
        catches both a FULL dropout (every closing fill missing — the old
        zero-sum case, trade baf60349, 2026-06-02) and a PARTIAL one (only some
        missing, so the realized sum is non-zero but still understated — trade
        cc593d7c, 2026-06-04, which the old `SUM(realized)=0` fingerprint
        silently missed). Entry-side drops are ignored — entries realize
        nothing, so a missing entry commission costs only ~$0.62 and doesn't
        understate P&L. The `|pnl_points|` floor still excludes genuine
        scratches, and the grace window excludes merely-delayed reports (they
        land seconds-to-minutes after the fill).
        """
        return cast(
            list[MissingBrokerPnlRow],
            await self.fetch(
                """
                SELECT t.id, t.ticker, t.direction, t.pnl_points, t.closed_at,
                       COUNT(e.id) AS fill_count
                FROM keryx_trades t
                JOIN ibkr_executions e ON e.keryx_trade_id = t.id
                WHERE t.status = 'closed'
                  AND t.backtest_run_id IS NULL
                  AND t.closed_at >= NOW() - make_interval(hours => $1)
                  AND t.closed_at <= NOW() - make_interval(mins => $2)
                  AND ABS(t.pnl_points) >= $3
                GROUP BY t.id, t.ticker, t.direction, t.pnl_points, t.closed_at
                HAVING bool_or(
                    e.side = CASE
                        WHEN t.direction IN ('short', 'bearish') THEN 'BOT'
                        ELSE 'SLD'
                    END
                    AND (e.commission IS NULL OR e.commission = 0)
                )
                ORDER BY t.closed_at DESC
                """,
                lookback_hours,
                grace_minutes,
                min_abs_points,
            ),
        )

    async def get_daily_pnl(self, target_date: date) -> BrokerDailyPnlResult:
        """Sum realized_pnl and commission for `target_date`'s trading session."""
        from utils.instruments import get_contract_multiplier

        start_utc, end_utc = session_range_utc(target_date)

        rows = await self.fetch(
            """
            SELECT ticker,
                   COALESCE(SUM(realized_pnl), 0) as realized_pnl,
                   COALESCE(SUM(commission), 0) as commission
            FROM ibkr_executions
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
            FROM ibkr_executions
            WHERE executed_at >= $1 AND executed_at < $2
              AND keryx_trade_id IS NULL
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
        """Get all IBKR fills linked to open or closing Keryx trades.

        Simple JOIN — no FIFO reconstruction. Returns fills across all tickers.
        """
        rows = await self.fetch(
            """
            SELECT e.id, e.keryx_trade_id, e.ibkr_exec_id, e.ibkr_order_id,
                   e.ticker, e.side, e.quantity, e.price, e.executed_at,
                   t.direction AS trade_direction,
                   t.entry_price AS trade_entry_price,
                   t.status AS trade_status
            FROM ibkr_executions e
            INNER JOIN keryx_trades t ON e.keryx_trade_id = t.id
            WHERE t.status IN ('open', 'closing')
              AND t.backtest_run_id IS NULL
            ORDER BY e.executed_at ASC
            """,
        )
        return cast(list[OpenPositionFillDict], list(rows))

    async def get_fifo_position_fills(
        self, ticker: str, ibkr_net_qty: int
    ) -> list[OpenPositionFillDict]:
        """Reconstruct which fills make up the IBKR open position using FIFO accounting.

        Walks backward through ALL fills for a ticker, collecting opening-side fills
        and subtracting closing-side fills until the target net quantity is reached.
        """
        if ibkr_net_qty == 0:
            return []

        rows = await self.fetch(
            """
            SELECT e.id, e.keryx_trade_id, e.ibkr_exec_id, e.ibkr_order_id,
                   e.ticker, e.side, e.quantity, e.price, e.executed_at,
                   t.direction AS trade_direction,
                   t.entry_price AS trade_entry_price,
                   t.status AS trade_status
            FROM ibkr_executions e
            LEFT JOIN keryx_trades t ON e.keryx_trade_id = t.id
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
