"""
Backtesting Service - Public API

Runs backtests using historical data with the same logic as live trading.

Usage:
    from services.backtesting import run_backtest

    result = await run_backtest(run_config, db_pool, trading_engine, config)
"""

from .backtest_service import (
    run_backtest,
    get_available_dates,
    is_backtest_running,
    cancel_backtest,
    deep_merge,
)

__all__ = [
    "run_backtest",
    "get_available_dates",
    "is_backtest_running",
    "cancel_backtest",
    "deep_merge",
]
