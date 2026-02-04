"""
Alert Consumer - Redis Stream consumer for processing TradingView alerts.

Consumes alerts from Redis Streams (published by the webhook service)
and processes them through the existing alert handlers.

Streams consumed:
- alerts:trade - Trade alerts (REV, REVM, MAC)
- alerts:level - Level alerts (MA, RVW, KDL, etc.)

Note: redis_bus imports are lazy to avoid loading redis module at import time.
This allows the module to be imported even when redis package isn't installed,
and the actual redis connection only happens when start_alert_consumers() is called.
"""

import asyncio
import os
from typing import Any, Callable, Optional

from handlers.alerts import handle_level_alert, handle_trade_alert
from services.price_cache import SpxPriceCache
from utils.logger import log_debug, log_error, log_info, log_warning


class AlertConsumer:
    """
    Consumes alerts from Redis Streams and processes them.

    Uses consumer groups for at-least-once delivery guarantees.
    Multiple API instances can share the workload via the same consumer group.
    """

    def __init__(
        self,
        get_db_pool: Callable,
        get_trading_engine: Callable,
        get_kokoro_tts: Callable,
        spx_price_cache: SpxPriceCache,
        is_approval_required_func: Callable,
    ):
        """
        Initialize the alert consumer.

        Args:
            get_db_pool: Function to get database pool
            get_trading_engine: Function to get trading engine
            get_kokoro_tts: Function to get TTS engine
            spx_price_cache: SPX price cache dict
            is_approval_required_func: Function to check approval requirements
        """
        self._get_db_pool = get_db_pool
        self._get_trading_engine = get_trading_engine
        self._get_kokoro_tts = get_kokoro_tts
        self._spx_price_cache = spx_price_cache
        self._is_approval_required = is_approval_required_func
        self._running = False
        self._tasks: list[asyncio.Task] = []

    async def start(self):
        """Start consuming from all alert streams."""
        if self._running:
            log_warning("AlertConsumer already running")
            return

        self._running = True

        # Lazy import redis_bus (only when actually starting)
        from events.redis_bus import (
            CONSUMER_GROUP_API,
            STREAM_LEVEL_ALERTS,
            STREAM_TRADE_ALERTS,
            get_redis_bus,
        )

        # Initialize Redis connection
        redis_bus = get_redis_bus()
        if not redis_bus.is_connected:
            connected = await redis_bus.connect()
            if not connected:
                log_warning("Redis not available - alert consumer disabled")
                self._running = False
                return

        # Start consumers for each stream
        log_info("Starting alert consumers...")

        # Trade alerts consumer
        await redis_bus.consume_stream(
            stream=STREAM_TRADE_ALERTS,
            group=CONSUMER_GROUP_API,
            handler=self._handle_trade_alert_message,
            consumer_name=f"api-{os.getpid()}-trade",
        )

        # Level alerts consumer
        await redis_bus.consume_stream(
            stream=STREAM_LEVEL_ALERTS,
            group=CONSUMER_GROUP_API,
            handler=self._handle_level_alert_message,
            consumer_name=f"api-{os.getpid()}-level",
        )

        log_info("Alert consumers started (trade + level streams)")

    async def stop(self):
        """Stop consuming alerts."""
        self._running = False
        for task in self._tasks:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._tasks.clear()
        log_info("Alert consumers stopped")

    async def _handle_trade_alert_message(self, message_id: str, data: dict[str, Any]):
        """
        Process a trade alert from Redis Stream.

        Args:
            message_id: Redis Stream message ID
            data: Alert data dict with 'message', 'ticker', 'source', 'received_at'
        """
        try:
            message = data.get("message", "")
            if not message:
                log_warning(f"Empty trade alert message: {message_id}")
                return

            ticker = data.get("ticker", "unknown")
            source = data.get("source", "unknown")

            log_debug(f"Processing trade alert {message_id}: {source} | {ticker}")

            # Get dependencies
            db_pool = self._get_db_pool()
            trading_engine = self._get_trading_engine()
            kokoro_tts = self._get_kokoro_tts()

            # Process through existing handler
            result = await handle_trade_alert(
                message=message,
                payload=None,  # No payload from Redis
                db_pool=db_pool,
                trading_engine=trading_engine,
                kokoro_tts=kokoro_tts,
                is_approval_required_func=self._is_approval_required,
            )

            trade_result = result.get("trade", {})
            action = (
                trade_result.get("action", "unknown")
                if isinstance(trade_result, dict)
                else "unknown"
            )
            log_debug(f"Trade alert {message_id} processed: {action}")

        except Exception as e:  # noqa: BLE001 - message consumer boundary
            log_error(f"Error processing trade alert {message_id}: {e}")
            # Don't re-raise - message was acked by the consumer loop

    async def _handle_level_alert_message(self, message_id: str, data: dict[str, Any]):
        """
        Process a level alert from Redis Stream.

        Args:
            message_id: Redis Stream message ID
            data: Alert data dict with 'message', 'ticker', 'source', 'received_at'
        """
        try:
            message = data.get("message", "")
            if not message:
                log_warning(f"Empty level alert message: {message_id}")
                return

            ticker = data.get("ticker", "unknown")
            source = data.get("source", "unknown")

            log_debug(f"Processing level alert {message_id}: {source} | {ticker}")

            # Get dependencies
            db_pool = self._get_db_pool()
            trading_engine = self._get_trading_engine()
            kokoro_tts = self._get_kokoro_tts()

            # Process through existing handler
            result = await handle_level_alert(
                message=message,
                db_pool=db_pool,
                trading_engine=trading_engine,
                spx_price_cache=self._spx_price_cache,
                kokoro_tts=kokoro_tts,
            )

            log_debug(f"Level alert {message_id} processed: {result.get('type', 'unknown')}")

        except Exception as e:  # noqa: BLE001 - message consumer boundary
            log_error(f"Error processing level alert {message_id}: {e}")
            # Don't re-raise - message was acked by the consumer loop


# Global consumer instance
_alert_consumer: Optional[AlertConsumer] = None


async def start_alert_consumers(
    get_db_pool: Callable,
    get_trading_engine: Callable,
    get_kokoro_tts: Callable,
    spx_price_cache: SpxPriceCache,
    is_approval_required_func: Callable,
) -> Optional[AlertConsumer]:
    """
    Start the alert consumers (called from main.py startup).

    Args:
        get_db_pool: Function to get database pool
        get_trading_engine: Function to get trading engine
        get_kokoro_tts: Function to get TTS engine
        spx_price_cache: SPX price cache dict
        is_approval_required_func: Function to check approval requirements

    Returns:
        AlertConsumer instance or None if Redis not available
    """
    global _alert_consumer

    # Check if Redis is configured
    redis_url = os.environ.get("REDIS_URL")
    if not redis_url:
        log_info("REDIS_URL not configured - alert consumer disabled (using direct webhook)")
        return None

    # Lazy import redis_bus (only when actually starting)
    from events.redis_bus import init_redis_bus

    # Initialize Redis bus
    try:
        await init_redis_bus(redis_url)
    except Exception as e:  # noqa: BLE001 - Redis init failure
        log_warning(f"Failed to initialize Redis: {e} - alert consumer disabled")
        return None

    # Create and start consumer
    _alert_consumer = AlertConsumer(
        get_db_pool=get_db_pool,
        get_trading_engine=get_trading_engine,
        get_kokoro_tts=get_kokoro_tts,
        spx_price_cache=spx_price_cache,
        is_approval_required_func=is_approval_required_func,
    )

    await _alert_consumer.start()
    return _alert_consumer


async def stop_alert_consumers():
    """Stop the alert consumers (called from main.py shutdown)."""
    global _alert_consumer

    if _alert_consumer:
        await _alert_consumer.stop()
        _alert_consumer = None

    # Close Redis connection
    from events.redis_bus import close_redis_bus

    await close_redis_bus()
