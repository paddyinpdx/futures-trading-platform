"""
Price Polling Scheduler

Polls underlying prices (MES, MNQ, SPX) at configurable intervals.
Updates in-memory cache and broadcasts to WebSocket clients.

Note: Currently DISABLED as TradingView alerts are used for price streaming.
"""

import asyncio
from datetime import datetime

import pytz

from utils.logger import log_debug, log_error
from utils.broadcaster import broadcast_price_update


async def price_polling_scheduler(config: dict, get_schwab_client, underlying_prices_cache: dict):
    """
    Poll underlying prices (MES, MNQ, SPX) every N seconds.
    Updates in-memory cache and broadcasts to WebSocket clients.
    Interval configurable via trading.yml price_polling.interval_seconds

    DISABLED: Now using TradingView alerts for price streaming.

    Args:
        config: Trading configuration dict
        get_schwab_client: Function that returns Schwab client
        underlying_prices_cache: In-memory cache for underlying prices
    """
    while True:
        # Get polling interval from config (default 30s)
        interval = config.get("price_polling", {}).get("interval_seconds", 30)
        await asyncio.sleep(interval)

        # Check if price polling is enabled
        if not config.get("price_polling", {}).get("enabled", False):
            continue

        schwab_client = get_schwab_client()

        # Check if any Schwab client is available
        if not schwab_client:
            continue

        try:
            # Poll each configured ticker
            for ticker, data in underlying_prices_cache.items():
                schwab_symbol = data["schwab_symbol"]

                try:
                    # Fetch price from Schwab
                    price = schwab_client.get_underlying_price(schwab_symbol)

                    if price:
                        # Update cache
                        underlying_prices_cache[ticker]["price"] = price
                        underlying_prices_cache[ticker]["last_update"] = datetime.now(pytz.UTC)

                        # Broadcast to WebSocket clients
                        await broadcast_price_update(ticker, price)

                        log_debug(f"Price updated: {ticker} ({schwab_symbol}) = {price:.2f}")

                except Exception as e:
                    log_error(f"Error fetching price for {ticker} ({schwab_symbol}): {e}")

        except Exception as e:
            log_error(f"Price polling scheduler error: {e}")
