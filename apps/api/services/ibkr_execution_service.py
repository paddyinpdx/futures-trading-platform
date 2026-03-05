"""
IBKR Execution Service

Captures IBKR fill/execution details and persists them to DB.
Registers as fill/commission callback on IBKRClient.
"""

import asyncio
import math
from datetime import datetime, timezone
from typing import Awaitable, Callable, Optional
from uuid import UUID

from ib_async import CommissionReport, Fill
from ib_async import Trade as IBTrade

from domain.types import TradeExecutionIBKRInput
from repositories.base import DbConnection
from repositories.trade_executions_ibkr import TradeExecutionIBKRRepository
from repositories.trades import TradeRepository
from repositories import Repositories
from services.trading.trade_logger import TradeLogger
from utils.logger import log_debug, log_error, log_info

# Callback type for finalize_close(trade_id, fill_price) -> Optional[TradeRow]
FinalizeCallback = Callable[[UUID, float], Awaitable[object]]

# Reverse map: IB symbol → Keryx ticker
_IB_TO_KERYX: dict[str, str] = {"MES": "MES", "MNQ": "MNQ"}


class IBKRExecutionService:
    """Captures and stores IBKR execution fills."""

    def __init__(self, db: DbConnection) -> None:
        self._db = db
        self._exec_repo = TradeExecutionIBKRRepository(db)
        self._trade_repo = TradeRepository(db)
        self._finalize_callback: Optional[FinalizeCallback] = None

    def set_finalize_callback(self, callback: FinalizeCallback) -> None:
        """Set callback for finalizing trades after IBKR fill confirmation."""
        self._finalize_callback = callback

    def on_fill(self, fill: Fill, *, from_sync: bool = False) -> None:
        """
        Callback for IBKRClient execDetailsEvent.

        Schedules async upsert on the running event loop.
        When from_sync=True (reconnect sync), skips fills that already exist.
        """
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._store_fill(fill, skip_existing=from_sync))
        except RuntimeError:
            log_error("No event loop for storing IBKR fill")

    def on_commission(self, trade: IBTrade, fill: Fill, report: CommissionReport) -> None:
        """
        Callback for IBKRClient commissionReportEvent.

        Updates commission/realized_pnl on the matching execution.
        """
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._store_commission(report))
        except RuntimeError:
            log_error("No event loop for storing IBKR commission")

    async def _store_fill(self, fill: Fill, *, skip_existing: bool = False) -> None:
        """Persist a fill to the database. When skip_existing=True, skip if already stored."""
        execution = fill.execution

        if skip_existing and await self._exec_repo.exists(execution.execId):
            return

        symbol = fill.contract.symbol if fill.contract else ""
        keryx_ticker = _IB_TO_KERYX.get(symbol, symbol)

        # Resolve trade_id from order_id
        trade_id = await self._resolve_trade_id(execution.orderId)

        data: TradeExecutionIBKRInput = {
            "trade_id": trade_id,
            "exec_id": execution.execId,
            "order_id": execution.orderId,
            "perm_id": execution.permId,
            "acct_number": execution.acctNumber,
            "ticker": keryx_ticker,
            "side": execution.side,
            "quantity": execution.shares,
            "price": execution.price,
            "avg_price": execution.avgPrice,
            "cum_qty": execution.cumQty,
            "exchange": execution.exchange,
            "order_ref": execution.orderRef or None,
            "executed_at": execution.time or datetime.now(timezone.utc),
        }

        # Extract commission from fill's commissionReport if available
        cr = fill.commissionReport
        if cr:
            if cr.commission is not None and not math.isnan(cr.commission):
                data["commission"] = cr.commission
                data["commission_currency"] = cr.currency or "USD"
            if cr.realizedPNL is not None and not math.isnan(cr.realizedPNL):
                data["realized_pnl"] = cr.realizedPNL

        try:
            row_id = await self._exec_repo.upsert(data)
            if row_id:
                log_info(
                    f"Stored IBKR fill: {execution.side} {execution.shares} "
                    f"{keryx_ticker} @ {execution.price} "
                    f"(execId={execution.execId}, trade_id={trade_id})"
                )
                # Reconcile exit price if this fill is for an exit order
                if trade_id:
                    await self._reconcile_exit_fill(
                        trade_id,
                        execution.orderId,
                        execution.price,
                        cum_qty=execution.cumQty,
                        avg_price=execution.avgPrice,
                    )
        except Exception as e:  # noqa: BLE001 - must not crash event loop
            log_error(f"Failed to store IBKR fill {execution.execId}: {e}")

    async def _store_commission(self, report: CommissionReport) -> None:
        """Update commission fields on an existing execution."""
        try:
            realized_pnl: Optional[float] = None
            if report.realizedPNL is not None:
                if not math.isnan(report.realizedPNL):
                    realized_pnl = report.realizedPNL

            commission: Optional[float] = report.commission
            if commission is not None:
                if math.isnan(commission):
                    commission = None

            if commission is None:
                return

            updated = await self._exec_repo.update_commission(
                exec_id=report.execId,
                commission=commission,
                commission_currency=report.currency or "USD",
                realized_pnl=realized_pnl,
            )
            if updated:
                log_debug(
                    f"Updated IBKR commission: execId={report.execId} "
                    f"commission={commission} pnl={realized_pnl}"
                )
        except Exception as e:  # noqa: BLE001 - must not crash event loop
            log_error(f"Failed to update IBKR commission {report.execId}: {e}")

    async def _resolve_trade_id(self, order_id: int) -> Optional[UUID]:
        """Resolve Keryx trade_id from IBKR order_id."""
        try:
            trade = await self._trade_repo.find_by_order_id(str(order_id))
            if trade:
                return trade["id"]
        except Exception as e:  # noqa: BLE001 - resolution failure is non-fatal
            log_debug(f"Could not resolve trade_id for orderId={order_id}: {e}")
        return None

    async def _reconcile_exit_fill(
        self,
        trade_id: UUID,
        order_id: int,
        fill_price: float,
        cum_qty: float = 0,
        avg_price: float = 0,
    ) -> None:
        """
        Handle exit fill for a trade: finalize closing trades or reconcile slippage.

        For trades in 'closing' state: checks if order is fully filled using
        IBKR cumQty, then calls finalize_close with the VWAP exit price.
        For already-closed trades: reconciles slippage as before.

        Entry price reconciliation is handled by check_live_orders().
        """
        try:
            trade = await self._trade_repo.get_trade_by_id(trade_id)
            if not trade:
                return

            order_id_str = str(order_id)

            # Skip entry orders — not an exit fill
            if order_id_str == trade.get("entry_order_id"):
                return

            # Reconcile stop order fills (slippage) and exit order fills
            is_stop = order_id_str == trade.get("stop_order_id")
            is_exit = order_id_str in (trade.get("exit_order_ids") or [])

            if not (is_stop or is_exit):
                return

            status = trade.get("status")

            if status == "closing":
                # Trade awaiting fill confirmation — check if fully filled
                raw_remaining = trade.get("remaining_quantity")
                remaining = raw_remaining if raw_remaining is not None else trade.get("quantity", 1)
                if cum_qty >= remaining and self._finalize_callback:
                    finalize_price = avg_price if avg_price > 0 else fill_price
                    log_info(
                        f"Exit fill complete for closing trade {trade_id}: "
                        f"cumQty={cum_qty}/{remaining}, avgPrice={finalize_price:.2f}"
                    )
                    await self._finalize_callback(trade_id, finalize_price)
                else:
                    log_info(
                        f"Partial exit fill for closing trade {trade_id}: "
                        f"cumQty={cum_qty}/{remaining} (orderId={order_id})"
                    )

            elif status == "open":
                if is_stop:
                    # Race condition: stop filled before set_closing() ran
                    remaining = trade.get("remaining_quantity") or trade.get("quantity", 1)
                    if cum_qty >= remaining and self._finalize_callback:
                        finalize_price = avg_price if avg_price > 0 else fill_price
                        log_info(
                            f"Stop fill on open trade {trade_id} (race): "
                            f"cumQty={cum_qty}/{remaining}, avgPrice={finalize_price:.2f}"
                        )
                        await self._finalize_callback(trade_id, finalize_price)
                elif is_exit:
                    # Scale-out fill — partial_close_trade() already recorded the exit.
                    # Reconcile fill price on the existing partial exit record.
                    reconcile_price = avg_price if avg_price > 0 else fill_price
                    log_info(
                        f"Scale-out fill for open trade {trade_id}: "
                        f"price={reconcile_price:.2f} (orderId={order_id})"
                    )
                    await self._reconcile_scale_out_fill(trade_id, order_id_str, reconcile_price)

            elif status == "closed":
                # Already closed — existing slippage reconciliation behavior
                reconcile_price = avg_price if avg_price > 0 else fill_price
                updated = await self._trade_repo.reconcile_exit_price(trade_id, reconcile_price)
                if updated:
                    old_price = trade.get("exit_price")
                    old_pnl = trade.get("pnl_points")
                    new_pnl = updated.get("pnl_points")
                    fill_type = "stop" if is_stop else "exit"
                    log_info(
                        f"Reconciled {fill_type} for trade {trade_id}: "
                        f"price {old_price} → {reconcile_price}, "
                        f"pnl_points {old_pnl} → {new_pnl} (orderId={order_id})"
                    )
                    # Log slippage to trade_logs for UI visibility
                    if old_price is not None and float(old_price) != reconcile_price:
                        slippage = reconcile_price - float(old_price)
                        logger = TradeLogger(Repositories(self._db))
                        await logger.log(
                            trade_id,
                            f"EXIT RECONCILED: {fill_type} fill ${reconcile_price:.2f} "
                            f"vs expected ${float(old_price):.2f} "
                            f"({slippage:+.2f} pts slippage), "
                            f"P&L corrected {old_pnl} → {new_pnl} pts",
                        )

        except Exception as e:  # noqa: BLE001 - reconciliation failure is non-fatal
            log_error(f"Failed to reconcile exit fill for trade {trade_id}: {e}")

    async def _reconcile_scale_out_fill(
        self, trade_id: UUID, order_id: str, fill_price: float
    ) -> None:
        """Reconcile a scale-out fill price on the latest partial exit row."""
        try:
            old_price = await self._trade_repo.reconcile_latest_partial_exit(trade_id, fill_price)
            if old_price is not None and float(old_price) != fill_price:
                slippage = fill_price - float(old_price)
                logger = TradeLogger(Repositories(self._db))
                await logger.log(
                    trade_id,
                    f"SCALE-OUT RECONCILED: fill ${fill_price:.2f} "
                    f"vs expected ${float(old_price):.2f} "
                    f"({slippage:+.2f} pts slippage, orderId={order_id})",
                )
        except Exception as e:  # noqa: BLE001 - reconciliation failure is non-fatal
            log_error(f"Failed to reconcile scale-out fill for trade {trade_id}: {e}")

    # Empty ticker means "sync all" — intentional for IBKR session-level sync
    async def sync_executions(self, ticker: str = "") -> int:
        """
        Manually sync all executions from IBKR (for refresh/backfill).

        This is called from the API endpoint, not from event callbacks.
        The IBKRClient is passed in since the service doesn't hold a reference.

        Returns:
            Number of executions synced.
        """
        # Import here to avoid circular dependency — called via API route
        from main import ibkr_client

        if ibkr_client is None or not ibkr_client.is_connected():
            return 0

        fills = await ibkr_client.get_executions(ticker)
        count = 0
        skipped = 0
        for fill in fills:
            exec_id = fill.execution.execId
            if await self._exec_repo.exists(exec_id):
                skipped += 1
                continue
            await self._store_fill(fill)
            count += 1

        if count > 0 or skipped > 0:
            log_info(
                f"Synced {count} new IBKR executions, skipped {skipped} existing "
                f"(ticker={ticker or 'all'})"
            )
        return count
