"""
P&L Calculator - Private module for profit/loss calculations

DO NOT IMPORT DIRECTLY - use TradeService public API instead.

Provides consistent P&L calculation across live trading and backtesting.
"""

from decimal import Decimal
from typing import Tuple, Union


def calculate_pnl(
    entry_price: Union[float, Decimal],
    exit_price: Union[float, Decimal],
    use_decimal: bool = True,
) -> Tuple[Union[Decimal, float], Union[Decimal, float], Union[Decimal, float]]:
    """
    Calculate P&L metrics.

    Args:
        entry_price: Entry price
        exit_price: Exit price
        use_decimal: If True, return Decimal types (for database storage)
                     If False, return float types (for backtesting)

    Returns:
        Tuple of (pnl, pnl_pct, pnl_dollars)
    """
    if use_decimal:
        entry = Decimal(str(entry_price))
        exit_val = Decimal(str(exit_price))

        pnl = exit_val - entry
        pnl_pct = round((pnl / entry * 100), 2) if entry > 0 else Decimal("0")
        pnl_dollars = pnl * 100

        return pnl, pnl_pct, pnl_dollars
    else:
        # For backtesting - use float for performance
        entry_f = float(entry_price)
        exit_f = float(exit_price)

        pnl_f = exit_f - entry_f
        pnl_pct_f = (pnl_f / entry_f * 100) if entry_f > 0 else 0.0
        pnl_dollars_f = pnl_f * 100

        return pnl_f, pnl_pct_f, pnl_dollars_f


def calculate_pnl_pct(
    entry_price: Union[float, Decimal],
    exit_price: Union[float, Decimal],
) -> float:
    """
    Quick calculation of just P&L percentage (for performance-critical code).

    Args:
        entry_price: Entry price
        exit_price: Exit price

    Returns:
        P&L percentage as float
    """
    entry = float(entry_price)
    exit_val = float(exit_price)
    return ((exit_val - entry) / entry * 100) if entry > 0 else 0.0
