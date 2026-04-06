"""
Unit tests for Redis Event Bus.

These tests use a mock Redis instance to verify behavior without
requiring an actual Redis server.

Requires: redis package (skip if not installed)
"""

import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import pytest

# Skip all tests in this module if redis is not installed
try:
    from events.redis_bus import (
        STREAM_TRADE_ALERTS,
        RedisEventBus,
        _serialize_for_redis,
        _deserialize_from_redis,
    )

    REDIS_AVAILABLE = True
except ImportError:
    REDIS_AVAILABLE = False

pytestmark = pytest.mark.skipif(not REDIS_AVAILABLE, reason="redis package not installed")


class TestSerializationHelpers:
    """Tests for serialization helpers."""

    def test_serialize_dict(self):
        """Test serializing a simple dict."""
        data = {"key": "value", "number": 42}
        result = _serialize_for_redis(data)
        assert json.loads(result) == data

    def test_serialize_with_datetime(self):
        """Test serializing dict with datetime."""
        dt = datetime(2024, 1, 15, 10, 30, 0, tzinfo=timezone.utc)
        data = {"timestamp": dt, "value": 123}
        result = _serialize_for_redis(data)
        parsed = json.loads(result)
        assert parsed["timestamp"] == "2024-01-15T10:30:00+00:00"
        assert parsed["value"] == 123

    def test_serialize_nested_dict(self):
        """Test serializing nested structure."""
        data = {
            "outer": {"inner": "value"},
            "list": [1, 2, 3],
        }
        result = _serialize_for_redis(data)
        assert json.loads(result) == data

    def test_deserialize_json(self):
        """Test deserializing JSON string."""
        data = '{"key": "value", "number": 42}'
        result = _deserialize_from_redis(data)
        assert result == {"key": "value", "number": 42}


class TestRedisEventBus:
    """Tests for RedisEventBus class."""

    @pytest.fixture
    def mock_redis(self):
        """Create a mock Redis client."""
        mock = AsyncMock()
        mock.ping = AsyncMock()
        mock.xadd = AsyncMock(return_value="1234567890-0")
        mock.publish = AsyncMock(return_value=1)
        mock.xgroup_create = AsyncMock()
        mock.xreadgroup = AsyncMock(return_value=[])
        mock.xack = AsyncMock()
        mock.close = AsyncMock()
        return mock

    @pytest.fixture
    def event_bus(self, mock_redis):
        """Create RedisEventBus with mocked Redis."""
        with patch("events.redis_bus.redis.from_url", return_value=mock_redis):
            bus = RedisEventBus("redis://localhost:6379")
            bus._redis = mock_redis
            return bus

    @pytest.mark.asyncio
    async def test_publish_stream(self, event_bus, mock_redis):
        """Test publishing to a Redis Stream."""
        data = {"message": "test", "ticker": "SPX"}

        result = await event_bus.publish_stream(STREAM_TRADE_ALERTS, data)

        assert result == "1234567890-0"
        mock_redis.xadd.assert_called_once()
        call_args = mock_redis.xadd.call_args
        assert call_args[0][0] == STREAM_TRADE_ALERTS

    @pytest.mark.asyncio
    async def test_publish_pubsub(self, event_bus, mock_redis):
        """Test publishing to Redis Pub/Sub."""
        data = {"price": 6000.0, "ticker": "SPX"}

        result = await event_bus.publish_pubsub("events:prices:SPX", data)

        assert result == 1
        mock_redis.publish.assert_called_once()

    @pytest.mark.asyncio
    async def test_publish_stream_when_disconnected(self):
        """Test that publish returns None when not connected."""
        bus = RedisEventBus()
        # Don't connect

        result = await bus.publish_stream(STREAM_TRADE_ALERTS, {"test": "data"})

        assert result is None

    @pytest.mark.asyncio
    async def test_is_connected_property(self, event_bus):
        """Test is_connected property."""
        assert event_bus.is_connected is True

        event_bus._redis = None
        assert event_bus.is_connected is False


class TestAlertRouting:
    """Tests for alert routing logic (mirrored from webhook)."""

    # Trade alert sources that go to alerts:trade stream
    TRADE_ALERT_SOURCES = {
        "REV",
        "REVM",
        "MAC",
        "ORB",
        "FVGREV",
        "FVGMO",
        "HLS",
        "BBREV_CROSS_SPX",
        "BBREV_DIV_SPX",
    }

    # Context alert sources that go to alerts:level stream
    # Note: CONTEXT_ALERT_SOURCES is the new name, but stream names unchanged
    CONTEXT_ALERT_SOURCES = {
        "KDL",
        "VPL",
        "FVG",
        "FVGNEW",
        "FVGFILL",
        "MA",
        "RVW",
        "2DVW",
        "PRICE",
    }

    def _get_alert_type(self, message: str) -> str:
        """Determine alert type (mirrored from webhook)."""
        if "|" not in message:
            return "trade"
        parts = message.split("|")
        if len(parts) < 2:
            return "unknown"
        source = parts[0].strip().upper()
        if source in self.TRADE_ALERT_SOURCES:
            return "trade"
        elif source in self.CONTEXT_ALERT_SOURCES:
            return "context"
        return "proximity"

    def test_get_alert_type_trade_rev(self):
        """Test trade alert detection for REV source."""
        message = "REV|MES!|Bullish|Pin Bar (75%)|6045.25"
        assert self._get_alert_type(message) == "trade"

    def test_get_alert_type_trade_mac(self):
        """Test trade alert detection for MAC source."""
        message = "MAC|SPX|bullish|Golden Cross|6000"
        assert self._get_alert_type(message) == "trade"

    def test_get_alert_type_context_ma(self):
        """Test context alert detection for MA source."""
        message = "MA|MES!|5m8EMA|6048.75"
        assert self._get_alert_type(message) == "context"

    def test_get_alert_type_context_kdl(self):
        """Test context alert detection for KDL source."""
        message = "KDL|SPX|settlement:6050|prior_high:6075"
        assert self._get_alert_type(message) == "context"

    def test_get_alert_type_natural_language(self):
        """Test natural language alert defaults to trade."""
        message = "SPX 5m Bullish reversal at 6045"
        assert self._get_alert_type(message) == "trade"
