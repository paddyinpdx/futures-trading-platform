"""
Backtesting Service - Public API

Runs backtests using historical data with the same logic as live trading.

Usage:
    from services.backtesting import run_backtest, run_date_range

    result = await run_backtest(db_pool, trade_manager, config)
    results = await run_date_range(db_pool, trade_manager, dates, profile_id)
"""

from .backtest_service import (
    run_backtest,
    run_date_range,
    get_available_dates,
    is_backtest_running,
    cancel_backtest,
    deep_merge,
)

__all__ = [
    "run_backtest",
    "run_date_range",
    "get_available_dates",
    "is_backtest_running",
    "cancel_backtest",
    "deep_merge",
]
