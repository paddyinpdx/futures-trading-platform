"""
Redis Event Bus - Redis-backed event bus for cross-process communication.

Provides two communication patterns:
1. Streams (durable): For alerts that become trades - at-least-once delivery
2. Pub/Sub (ephemeral): For UI updates and price broadcasts - fire-and-forget

Stream Naming:
- alerts:trade - Trade alerts from TradingView (REV, MAC, REVM)
- alerts:level - Level updates (MA, RVW, KDL, etc.)

Pub/Sub Channels:
- prices:{ticker} - Price updates for specific ticker
- ui:updates - General UI notifications

Consumer Groups:
- api-consumers - Main API processing group for alerts
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Awaitable
from datetime import datetime
from typing import Callable, Optional, cast

import redis.asyncio as redis

from domain.types import JsonValue
from utils.logger import log_debug, log_error, log_info, log_warning

# Stream names
STREAM_TRADE_ALERTS = "alerts:trade"
STREAM_LEVEL_ALERTS = "alerts:level"

# Consumer group names
CONSUMER_GROUP_API = "api-consumers"

# Default Redis URL
DEFAULT_REDIS_URL = "redis://localhost:6379"


def _serialize_for_redis(data: object) -> str:
    """Serialize data for Redis storage (convert to JSON string)."""

    def serialize_value(v: object) -> JsonValue:
        if isinstance(v, datetime):
            return v.isoformat()
        if hasattr(v, "__dict__"):
            return {
                k: serialize_value(val) for k, val in v.__dict__.items() if not k.startswith("_")
            }
        if isinstance(v, dict):
            return {k: serialize_value(val) for k, val in v.items()}
        if isinstance(v, (list, tuple)):
            return [serialize_value(item) for item in v]
        return cast(JsonValue, v)

    if hasattr(data, "__dict__"):
        data = {k: serialize_value(v) for k, v in data.__dict__.items() if not k.startswith("_")}
    elif isinstance(data, dict):
        data = serialize_value(data)
    return json.dumps(data, default=str)


def _deserialize_from_redis(data: str) -> dict[str, JsonValue]:
    """Deserialize data from Redis storage."""
    result: dict[str, JsonValue] = json.loads(data)
    return result


class RedisEventBus:
    """
    Redis-backed event bus for cross-process communication.

    Supports two patterns:
    - Streams: Durable message queues with consumer groups (for alerts)
    - Pub/Sub: Ephemeral broadcast channels (for UI updates)
    """

    def __init__(self, redis_url: Optional[str] = None) -> None:
        """
        Initialize Redis event bus.

        Args:
            redis_url: Redis connection URL. Defaults to REDIS_URL env var or localhost.
        """
        self._redis_url = redis_url or os.environ.get("REDIS_URL", DEFAULT_REDIS_URL)
        self._redis: Optional[redis.Redis] = None
        self._pubsub: Optional[redis.client.PubSub] = None
        self._pubsub_task: Optional[asyncio.Task[None]] = None
        self._pubsub_handlers: dict[str, list[Callable[..., Awaitable[object]]]] = {}  # type: ignore[explicit-any]  # Generic handler
        self._stream_handlers: dict[str, list[Callable[..., Awaitable[object]]]] = {}  # type: ignore[explicit-any]  # Generic handler
        self._consumer_tasks: dict[str, asyncio.Task[None]] = {}
        self._instance_id = os.getpid()
        self._shutdown = False

    async def connect(self) -> bool:
        """
        Connect to Redis.

        Returns:
            True if connected successfully, False otherwise.
        """
        if self._redis is not None:
            return True

        try:
            self._redis = redis.from_url(
                self._redis_url,
                encoding="utf-8",
                decode_responses=True,
            )
            # Test connection. Cast because redis-py stubs (7.x and 8.x both)
            # type the async ping() as a union that includes a bare bool —
            # mypy then refuses the await on the union. The runtime always
            # returns an awaitable on the async client.
            await cast("Awaitable[bool]", self._redis.ping())
            log_info(f"Redis connected: {self._redis_url}")
            return True
        except Exception as e:  # noqa: BLE001 - Redis connection failure
            log_error(f"Redis connection failed: {e}")
            self._redis = None
            return False

    async def disconnect(self) -> None:
        """Disconnect from Redis and cleanup."""
        self._shutdown = True

        # Cancel consumer tasks
        for _stream, task in self._consumer_tasks.items():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._consumer_tasks.clear()

        # Cancel pubsub task
        if self._pubsub_task:
            self._pubsub_task.cancel()
            try:
                await self._pubsub_task
            except asyncio.CancelledError:
                pass

        # Close pubsub
        if self._pubsub:
            await self._pubsub.close()
            self._pubsub = None

        # Close redis
        if self._redis:
            await self._redis.close()
            self._redis = None

        log_info("Redis disconnected")

    @property
    def is_connected(self) -> bool:
        """Check if connected to Redis."""
        return self._redis is not None

    # =========================================================================
    # Stream Operations (Durable - for alerts)
    # =========================================================================

    async def publish_stream(self, stream: str, data: object) -> Optional[str]:
        """
        Publish message to a Redis Stream (durable).

        Args:
            stream: Stream name (e.g., "alerts:trade")
            data: Message data (dict or dataclass)

        Returns:
            Message ID if successful, None otherwise.
        """
        if not self._redis:
            log_warning(f"Redis not connected, cannot publish to stream {stream}")
            return None

        try:
            # Serialize data
            payload = _serialize_for_redis(data)

            # Add to stream with auto-generated ID.
            # decode_responses=True on the client makes xadd return str at
            # runtime, but the redis-py stubs declare bytes|str. Cast at the
            # boundary so downstream code (and the f-string here) sees str.
            message_id = cast("str", await self._redis.xadd(stream, {"data": payload}))
            log_debug(f"Published to stream {stream}: {message_id}")
            return message_id if message_id else None
        except Exception as e:  # noqa: BLE001 - Redis stream publish failure
            log_error(f"Failed to publish to stream {stream}: {e}")
            return None

    async def consume_stream(  # type: ignore[explicit-any]  # Generic handler Callable
        self,
        stream: str,
        group: str,
        handler: Callable[..., Awaitable[object]],
        consumer_name: Optional[str] = None,
        batch_size: int = 10,
        block_ms: int = 5000,
    ) -> None:
        """
        Start consuming from a Redis Stream with consumer group.

        Args:
            stream: Stream name
            group: Consumer group name
            handler: Async function to handle messages: async def handler(message_id, data)
            consumer_name: Unique consumer name (defaults to pid-based)
            batch_size: Number of messages to read at once
            block_ms: Block timeout in milliseconds
        """
        if not self._redis:
            log_error("Redis not connected, cannot consume stream")
            return

        consumer = consumer_name or f"consumer-{self._instance_id}"

        # Create consumer group if it doesn't exist
        try:
            await self._redis.xgroup_create(stream, group, id="0", mkstream=True)
            log_info(f"Created consumer group {group} for stream {stream}")
        except redis.ResponseError as e:
            if "BUSYGROUP" not in str(e):
                raise
            # Group already exists, that's fine

        if stream not in self._stream_handlers:
            self._stream_handlers[stream] = []
        self._stream_handlers[stream].append(handler)

        task_key = f"{stream}:{group}"
        if task_key not in self._consumer_tasks:
            task = asyncio.create_task(
                self._consume_loop(stream, group, consumer, batch_size, block_ms)
            )
            self._consumer_tasks[task_key] = task
            log_info(f"Started consumer for {stream} in group {group}")

    async def _consume_loop(
        self,
        stream: str,
        group: str,
        consumer: str,
        batch_size: int,
        block_ms: int,
    ) -> None:
        """Internal consumer loop for stream processing."""
        while not self._shutdown:
            try:
                if self._redis is None:
                    await asyncio.sleep(1)
                    continue

                # Read new messages.
                # decode_responses=True on the client makes the runtime shape
                # the legacy nested-str form; redis-py 8.x XReadGroupResponse
                # is a loose union (list[Any] | dict[...]) that doesn't model
                # that flag, so narrow at the boundary.
                raw_messages = await self._redis.xreadgroup(
                    groupname=group,
                    consumername=consumer,
                    streams={stream: ">"},
                    count=batch_size,
                    block=block_ms,
                )

                if not raw_messages:
                    continue

                messages = cast(
                    "list[tuple[str, list[tuple[str, dict[str, str]]]]]",
                    raw_messages,
                )
                for stream_name, entries in messages:
                    for message_id, fields in entries:
                        try:
                            data = _deserialize_from_redis(fields.get("data", "{}"))

                            handlers = self._stream_handlers.get(stream_name, [])
                            for handler in handlers:
                                try:
                                    await handler(message_id, data)
                                except Exception as e:  # noqa: BLE001 - stream handler boundary
                                    log_error(f"Stream handler error: {e}")

                            if self._redis:
                                await self._redis.xack(stream_name, group, message_id)
                            log_debug(f"Processed and acked message {message_id}")
                        except Exception as e:  # noqa: BLE001 - message processing boundary
                            log_error(f"Error processing message {message_id}: {e}")

            except asyncio.CancelledError:
                break
            except Exception as e:  # noqa: BLE001 - consumer loop boundary
                log_error(f"Consumer loop error: {e}")
                await asyncio.sleep(1)  # Brief pause before retry

    async def get_pending_count(self, stream: str, group: str) -> int:
        """Get count of pending (unacknowledged) messages in a consumer group."""
        if not self._redis:
            return 0

        try:
            info = await self._redis.xpending(stream, group)
            return info["pending"] if info else 0
        except Exception as e:  # noqa: BLE001 - Redis query failure
            log_error(f"Failed to get pending count: {e}")
            return 0

    # =========================================================================
    # Pub/Sub Operations (Ephemeral - for UI updates)
    # =========================================================================

    async def publish_pubsub(self, channel: str, data: object) -> int:
        """
        Publish message to a Redis Pub/Sub channel (ephemeral).

        Args:
            channel: Channel name (e.g., "prices:SPX")
            data: Message data

        Returns:
            Number of subscribers that received the message.
        """
        if not self._redis:
            log_warning(f"Redis not connected, cannot publish to channel {channel}")
            return 0

        try:
            payload = _serialize_for_redis(data)
            count = await self._redis.publish(channel, payload)
            log_debug(f"Published to channel {channel}: {count} receivers")
            return int(count) if count else 0
        except Exception as e:  # noqa: BLE001 - Redis publish failure
            log_error(f"Failed to publish to channel {channel}: {e}")
            return 0

    async def subscribe_pubsub(  # type: ignore[explicit-any]  # Generic handler Callable
        self, channel: str, handler: Callable[..., Awaitable[object]]
    ) -> None:
        """
        Subscribe to a Redis Pub/Sub channel.

        Args:
            channel: Channel name (supports patterns like "prices:*")
            handler: Async function to handle messages: async def handler(channel, data)
        """
        if not self._redis:
            log_error("Redis not connected, cannot subscribe")
            return

        if channel not in self._pubsub_handlers:
            self._pubsub_handlers[channel] = []
        self._pubsub_handlers[channel].append(handler)

        if self._pubsub is None:
            self._pubsub = self._redis.pubsub()

        if "*" in channel:
            await self._pubsub.psubscribe(channel)
        else:
            await self._pubsub.subscribe(channel)

        log_info(f"Subscribed to channel {channel}")

        if self._pubsub_task is None:
            self._pubsub_task = asyncio.create_task(self._pubsub_loop())

    async def _pubsub_loop(self) -> None:
        """Internal pubsub listener loop."""
        while not self._shutdown and self._pubsub:
            try:
                message = await self._pubsub.get_message(
                    ignore_subscribe_messages=True, timeout=1.0
                )

                if message is None:
                    continue

                channel = message.get("channel") or message.get("pattern")
                data_str = message.get("data")

                if not channel or not data_str:
                    continue

                try:
                    data = _deserialize_from_redis(data_str)
                except json.JSONDecodeError:
                    data = data_str

                handlers_called = set()
                for pattern, handlers in self._pubsub_handlers.items():
                    if pattern == channel or (
                        "*" in pattern and self._matches_pattern(pattern, channel)
                    ):
                        for handler in handlers:
                            if handler not in handlers_called:
                                handlers_called.add(handler)
                                try:
                                    await handler(channel, data)
                                except Exception as e:  # noqa: BLE001 - pubsub handler boundary
                                    log_error(f"Pub/sub handler error: {e}")

            except asyncio.CancelledError:
                break
            except Exception as e:  # noqa: BLE001 - pubsub loop boundary
                log_error(f"Pub/sub loop error: {e}")
                await asyncio.sleep(0.1)

    def _matches_pattern(self, pattern: str, channel: str) -> bool:
        """Check if channel matches a pattern (simple glob matching)."""
        import fnmatch

        return fnmatch.fnmatch(channel, pattern)


# =============================================================================
# Global Instance Management
# =============================================================================

_redis_bus: Optional[RedisEventBus] = None


def get_redis_bus() -> RedisEventBus:
    """Get the global RedisEventBus instance, creating if needed."""
    global _redis_bus
    if _redis_bus is None:
        _redis_bus = RedisEventBus()
    return _redis_bus


async def init_redis_bus(redis_url: Optional[str] = None) -> RedisEventBus:
    """
    Initialize and connect the global RedisEventBus instance.

    Args:
        redis_url: Optional Redis URL override.

    Returns:
        Connected RedisEventBus instance.
    """
    global _redis_bus
    _redis_bus = RedisEventBus(redis_url)
    await _redis_bus.connect()
    return _redis_bus


async def close_redis_bus() -> None:
    """Close the global RedisEventBus instance."""
    global _redis_bus
    if _redis_bus:
        await _redis_bus.disconnect()
        _redis_bus = None
