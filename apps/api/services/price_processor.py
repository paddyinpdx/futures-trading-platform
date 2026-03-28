"""
Price Processor Service

Single entry point for processing price updates from any source (TradingView, IBKR).
Publishes PriceUpdatedEvent to the event bus. Subscribers handle all downstream
logic (WebSocket broadcast, trade monitoring, P&L snapshots).

DB writes are handled by IBKRPriceIngestPubService's batch flush loop.
"""

from datetime import datetime

import pytz

from domain.types import PriceUpdateResultDict
from events import PriceUpdatedEvent, get_event_bus
from utils.logger import log_debug, log_error


async def process_price_update(
    ticker: str,
    price: float,
    source: str,
) -> PriceUpdateResultDict:
    """
    Process a price update from any source.

    Publishes a PriceUpdatedEvent to the event bus. All downstream logic
    (WebSocket broadcast, trade monitoring, P&L snapshots) is handled by
    event subscribers — no direct trade engine calls here.

    DB writes are handled separately by PriceService's batch flush loop.
    """
    result: PriceUpdateResultDict = {
        "ticker": ticker,
        "price": price,
        "source": source,
        "stored": False,
        "broadcast": False,
    }

    # Publish price event — subscribers handle everything downstream
    try:
        price_event = PriceUpdatedEvent(
            ticker=ticker,
            price=price,
            timestamp=datetime.now(pytz.UTC),
            source=source,
        )
        await get_event_bus().publish("PriceUpdatedEvent", price_event)
        result["broadcast"] = True
    except Exception as e:  # noqa: BLE001 - event publish failure
        log_error(f"Failed to publish price event: {e}")

    log_debug(f"Price update: {ticker} ${price:.2f} {source}")

    return result
