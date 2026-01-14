"""
Price Polling Scheduler

Polls underlying prices (MES, MNQ, SPX) from Schwab API at configurable intervals.
Delegates to price_processor for storage, caching, broadcasting, and trade monitoring.
"""

import asyncio

from services.price_processor import process_price_update
from utils.logger import log_error, log_info


async def price_polling_scheduler(
    config: dict,
    get_schwab_client,
    underlying_prices_cache: dict,
    get_db_pool,
    get_trading_engine=None,
    get_kokoro_tts=None,
):
    """
    Poll underlying prices (MES, MNQ, SPX) every N seconds from Schwab API.

    Delegates to price_processor.process_price_update() which handles:
    - Storage to database
    - In-memory cache updates
    - WebSocket broadcasts
    - Trade monitoring (pending orders, exits)
    - TTS announcements

    Interval configurable via trading.yml price_polling.interval_seconds

    Args:
        config: Trading configuration dict
        get_schwab_client: Function that returns Schwab client
        underlying_prices_cache: In-memory cache for underlying prices
        get_db_pool: Function that returns database connection pool
        get_trading_engine: Function that returns trading engine (optional)
        get_kokoro_tts: Function that returns TTS instance (optional)
    """
    # Log startup
    trading_config = config.get("trading", {})
    polling_config = trading_config.get("price_polling", {})
    enabled = polling_config.get("enabled", False)
    interval = polling_config.get("interval_seconds", 30)
    tickers = list(underlying_prices_cache.keys())
    log_info(
        f"Price polling scheduler started (enabled={enabled}, interval={interval}s, tickers={tickers})"
    )

    first_run = True

    while True:
        # Get polling config (nested under trading)
        trading_config = config.get("trading", {})
        polling_config = trading_config.get("price_polling", {})
        interval = polling_config.get("interval_seconds", 30)

        # Sleep first (except on first run to get prices immediately)
        if not first_run:
            await asyncio.sleep(interval)
        first_run = False

        # Check if price polling is enabled
        if not polling_config.get("enabled", False):
            continue

        schwab_client = get_schwab_client()

        # Check if Schwab client is available
        if not schwab_client:
            continue

        # Get trading engine and TTS if available
        trading_engine = get_trading_engine() if get_trading_engine else None
        kokoro_tts = get_kokoro_tts() if get_kokoro_tts else None
        db_pool = get_db_pool() if get_db_pool else None

        try:
            # Poll each configured ticker
            for ticker, data in underlying_prices_cache.items():
                schwab_symbol = data["schwab_symbol"]

                try:
                    # Fetch price from Schwab
                    price = schwab_client.get_underlying_price(schwab_symbol)

                    if price:
                        # Delegate to price processor for all downstream handling
                        await process_price_update(
                            ticker=ticker,
                            price=price,
                            source="SCHWAB",
                            db_pool=db_pool,
                            underlying_prices_cache=underlying_prices_cache,
                            trading_engine=trading_engine,
                            kokoro_tts=kokoro_tts,
                        )

                except Exception as e:
                    log_error(f"Error fetching price for {ticker} ({schwab_symbol}): {e}")

        except Exception as e:
            log_error(f"Price polling scheduler error: {e}")
