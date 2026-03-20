"""
Contract Rollover Service

Detects IBKR contract rollovers, computes offsets, and auto-adjusts
incoming TV alert prices during the mismatch window.

The rollover schedule is pre-populated in the contract_rollovers table.
When IBKR detects a contract switch, the existing schedule row is updated
with detected_at and the computed offset.

Module-level state tracks active rollover adjustments per ticker.
"""

import json
from datetime import date
from decimal import Decimal
from typing import Optional, cast

from repositories.contract_rollovers import ContractRolloverRepository
from utils.logger import log_info, log_warning


# Per-ticker rollover adjustment state (module-level singleton)
_active_adjustments: dict[str, "_RolloverAdjustment"] = {}


class _RolloverAdjustment:
    """In-memory state for an active rollover adjustment."""

    __slots__ = ("ticker", "roll_date", "offset_points")

    def __init__(
        self,
        ticker: str,
        roll_date: date,
        offset_points: Decimal,
    ):
        self.ticker = ticker
        self.roll_date = roll_date
        self.offset_points = offset_points


def get_active_adjustment(ticker: str) -> Optional[_RolloverAdjustment]:
    """Get the active rollover adjustment for a ticker, if any."""
    return _active_adjustments.get(ticker)


def is_adjustment_active(ticker: str) -> bool:
    """Check if rollover adjustment is active for a ticker."""
    return ticker in _active_adjustments


async def detect_rollover(
    db_pool,
    ticker: str,
    old_contract: str,
    new_contract: str,
    old_price: Optional[float],
    new_price: Optional[float],
) -> Optional[int]:
    """Record a rollover detection on the pre-populated schedule row.

    Called from IBKRClient._qualify_and_subscribe() when localSymbol changes.
    Finds the nearest undetected schedule row and marks it as detected.

    Args:
        db_pool: Database connection pool
        ticker: Base ticker (e.g., "MNQ")
        old_contract: Previous contract (e.g., "MNQH6")
        new_contract: New contract (e.g., "MNQM6")
        old_price: Last known price on old contract (may be None)
        new_price: First price on new contract (may be None)

    Returns:
        Rollover row id, or None on failure
    """
    # Compute offset if both prices available
    offset: Optional[Decimal] = None
    if old_price is not None and new_price is not None:
        offset = Decimal(str(round(new_price - old_price, 2)))
        log_info(
            f"Rollover offset computed: {ticker} {old_contract}→{new_contract} "
            f"offset={offset} pts ({old_price:.2f}→{new_price:.2f})"
        )
    else:
        log_warning(
            f"Rollover detected but cannot compute offset: {ticker} "
            f"{old_contract}→{new_contract} (old_price={old_price}, new_price={new_price})"
        )

    # Find and update the nearest undetected schedule row
    repo = ContractRolloverRepository(db_pool)
    row = await repo.get_nearest_undetected(ticker)

    if not row:
        log_warning(f"No undetected rollover schedule row found for {ticker}")
        return None

    roll_date_val = cast(date, row["roll_date"])

    notes = f"{old_contract}→{new_contract}"
    if offset is not None:
        notes += f" offset={offset} from IBKR prices"

    row_id = await repo.mark_detected(ticker, roll_date_val, offset, notes)

    # Activate adjustment mode if we have an offset
    if offset is not None and offset != 0:
        _active_adjustments[ticker] = _RolloverAdjustment(
            ticker=ticker,
            roll_date=roll_date_val,
            offset_points=offset,
        )
        log_info(f"Rollover adjustment activated: {ticker} +{offset} pts")

    return row_id


def adjust_alert_price(ticker: str, price: float) -> tuple[float, Optional[float]]:
    """Adjust an incoming TV alert price for active rollover.

    Returns:
        (adjusted_price, original_price) if adjustment active
        (price, None) if no adjustment needed
    """
    adj = _active_adjustments.get(ticker)
    if adj is None:
        return price, None

    original = price
    adjusted = price + float(adj.offset_points)
    return adjusted, original


async def check_convergence(
    db_pool,
    ticker: str,
    alert_price: float,
    ibkr_price: float,
) -> bool:
    """Check if TV has converged with IBKR (end of mismatch window).

    Args:
        db_pool: Database connection pool
        ticker: Base ticker
        alert_price: Raw (unadjusted) TV alert price
        ibkr_price: Current IBKR price

    Returns:
        True if convergence detected and adjustment deactivated
    """
    adj = _active_adjustments.get(ticker)
    if adj is None:
        return False

    # Convergence thresholds per ticker
    threshold = 10.0 if "NQ" in ticker else 5.0

    if abs(alert_price - ibkr_price) < threshold:
        log_info(
            f"TV convergence detected: {ticker} alert={alert_price:.2f} "
            f"ibkr={ibkr_price:.2f} (diff={abs(alert_price - ibkr_price):.2f} < {threshold})"
        )
        # Mark convergence in DB
        repo = ContractRolloverRepository(db_pool)
        await repo.mark_tv_converged(ticker, adj.roll_date)
        # Deactivate adjustment
        del _active_adjustments[ticker]
        return True

    return False


async def adjust_open_trades(
    trade_service,
    ticker: str,
    offset: Decimal,
) -> int:
    """Adjust open trades' entry and exit prices after rollover detection.

    Returns count of trades adjusted.
    """
    trades = await trade_service.trade_repo.get_open_trades_by_ticker(ticker)
    adjusted = 0
    for trade in trades:
        trade_id = trade["id"]
        entry_price = Decimal(str(trade["entry_price"]))
        new_entry = entry_price + offset

        # Adjust exit_settings (stop loss, TP targets)
        exit_settings = trade.get("exit_settings")
        if isinstance(exit_settings, str):
            exit_settings = json.loads(exit_settings)
        if exit_settings:
            sl = exit_settings.get("stop_loss")
            if sl and sl.get("price") is not None:
                sl["price"] = float(Decimal(str(sl["price"])) + offset)

            for target in exit_settings.get("targets", []):
                if target.get("level_price") is not None:
                    target["level_price"] = float(Decimal(str(target["level_price"])) + offset)

        await trade_service.trade_repo.adjust_for_rollover(
            trade_id,
            new_entry,
            json.dumps(exit_settings) if exit_settings else None,
        )
        adjusted += 1

    if adjusted:
        log_info(f"Adjusted {adjusted} open trades for {ticker} rollover (offset={offset})")
    return adjusted


async def get_active_rollovers(db_pool) -> list[dict[str, object]]:
    """Get all active (needing attention) rollovers for health endpoint."""
    repo = ContractRolloverRepository(db_pool)
    return await repo.get_active()
