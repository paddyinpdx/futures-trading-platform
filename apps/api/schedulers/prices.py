"""
Price Polling Scheduler

Polls underlying prices every 5 seconds using the unified PriceService.
All downstream handling (storage, caching, broadcasting, trade monitoring)
is delegated to the PriceService.
"""

import asyncio
from typing import Callable, Dict

from services.price_service import PRICE_INTERVAL_SECONDS, PriceService
from utils.logger import log_error, log_info


async def price_polling_scheduler(
    price_service: PriceService,
    underlying_prices_cache: Dict[str, dict],
    enabled_check: Callable[[], bool] = None,
):
    """
    Poll underlying prices every 5 seconds.

    Uses PriceService for fetching (with fallback chain) and handling
    all downstream events (storage, caching, broadcasting, trade monitoring).

    Args:
        price_service: Unified PriceService instance
        underlying_prices_cache: Dict of tickers to poll (keys are ticker symbols)
        enabled_check: Optional function to check if polling is enabled
    """
    tickers = list(underlying_prices_cache.keys())
    log_info(
        f"Price polling scheduler started (interval={PRICE_INTERVAL_SECONDS}s, tickers={tickers})"
    )

    first_run = True

    while True:
        # Sleep first (except on first run to get prices immediately)
        if not first_run:
            await asyncio.sleep(PRICE_INTERVAL_SECONDS)
        first_run = False

        # Check if polling is enabled (if check function provided)
        if enabled_check and not enabled_check():
            continue

        try:
            # Poll each ticker
            for ticker in underlying_prices_cache.keys():
                try:
                    # PriceService handles fallback chain and downstream events
                    price = await price_service.get_price(ticker)

                    if price is not None:
                        # Trigger downstream events (store, cache, broadcast, trade monitoring)
                        await price_service.on_price_update(
                            ticker=ticker,
                            price=price,
                            source="POLL",
                        )

                except Exception as e:
                    log_error(f"Error polling price for {ticker}: {e}")

        except Exception as e:
            log_error(f"Price polling scheduler error: {e}")
