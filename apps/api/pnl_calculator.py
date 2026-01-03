"""
P&L Calculator - Shared module for profit/loss calculations

Provides consistent P&L calculation across live trading and backtesting.
"""

from decimal import Decimal
from typing import Tuple, Union


def calculate_pnl(
    entry_price: Union[float, Decimal],
    exit_price: Union[float, Decimal],
    use_decimal: bool = True
) -> Tuple[Union[Decimal, float], Union[Decimal, float], Union[Decimal, float]]:
    """
    Calculate option P&L metrics.

    Args:
        entry_price: Entry option price
        exit_price: Exit option price
        use_decimal: If True, return Decimal types (for database storage)
                     If False, return float types (for backtesting)

    Returns:
        Tuple of (option_pnl, option_pnl_pct, option_pnl_dollars)
    """
    if use_decimal:
        entry = Decimal(str(entry_price))
        exit = Decimal(str(exit_price))

        option_pnl = exit - entry
        option_pnl_pct = round((option_pnl / entry * 100), 2) if entry > 0 else Decimal("0")
        option_pnl_dollars = option_pnl * 100

        return option_pnl, option_pnl_pct, option_pnl_dollars
    else:
        # For backtesting - use float for performance
        entry = float(entry_price)
        exit = float(exit_price)

        option_pnl = exit - entry
        option_pnl_pct = (option_pnl / entry * 100) if entry > 0 else 0.0
        option_pnl_dollars = option_pnl * 100

        return option_pnl, option_pnl_pct, option_pnl_dollars


def calculate_pnl_pct(entry_price: Union[float, Decimal], exit_price: Union[float, Decimal]) -> float:
    """
    Quick calculation of just P&L percentage (for performance-critical code).

    Args:
        entry_price: Entry option price
        exit_price: Exit option price

    Returns:
        P&L percentage as float
    """
    entry = float(entry_price)
    exit = float(exit_price)
    return ((exit - entry) / entry * 100) if entry > 0 else 0.0
