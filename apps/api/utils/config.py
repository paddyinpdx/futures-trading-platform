"""
Trading configuration utilities.
"""


def get_trading_account_label(*, is_backtest: bool, live_trading: bool) -> str:
    """Derive the trading_account label for trades.

    Args:
        is_backtest: True if this is a backtest trade
        live_trading: Value of the live_trading system setting

    Returns:
        "Backtest", "Live", or "Paper"
    """
    if is_backtest:
        return "Backtest"
    return "Live" if live_trading else "Paper"
