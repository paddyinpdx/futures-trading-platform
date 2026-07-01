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
    """Tests for alert routing via the real get_alert_type() function.

    These tests use the actual shared.alert_constants.get_alert_type to catch
    routing mismatches (e.g., source missing from TRADE_ALERT_SOURCES).
    """

    def test_trade_fvgrev(self):
        from shared.alert_constants import get_alert_type

        assert get_alert_type("FVGREV|MES!|bearish|FVG Reversal|6020") == "trade"

    def test_trade_bbrev_cross_mnq(self):
        from shared.alert_constants import get_alert_type

        assert get_alert_type("BBREV_CROSS|MNQ1!|bullish|BB %B crossover|24200") == "trade"

    def test_trade_spx_0dte_rev_cross(self):
        from shared.alert_constants import get_alert_type

        assert (
            get_alert_type("SPX_0DTE_REV_CROSS|SPX|bullish|BB %B crossover|6590|6590C") == "trade"
        )

    def test_trade_spx_0dte_rev_div(self):
        from shared.alert_constants import get_alert_type

        assert (
            get_alert_type("SPX_0DTE_REV_DIV|SPX|bearish|Bearish divergence|6480|6480P") == "trade"
        )

    def test_context_ma(self):
        from shared.alert_constants import get_alert_type

        assert get_alert_type("MA|MES!|5m8EMA|6048.75") == "context"

    def test_context_kdl(self):
        from shared.alert_constants import get_alert_type

        assert get_alert_type("KDL|SPX|settlement:6050|prior_high:6075") == "context"

    def test_natural_language_defaults_to_trade(self):
        from shared.alert_constants import get_alert_type

        assert get_alert_type("SPX 5m Bullish reversal at 6045") == "trade"

    def test_unknown_source_routes_to_level_stream(self):
        # An unrecognized pipe source routes to the level stream ("context"), where the
        # context handler logs-and-drops it. The old "proximity" label + level_alerts
        # store were removed.
        from shared.alert_constants import get_alert_type

        assert get_alert_type("UNKNOWN|MES!|bullish|foo|6000") == "context"

    def test_every_trade_source_routes_as_trade(self):
        """Every source in TRADE_ALERT_SOURCES must route as 'trade'."""
        from shared.alert_constants import TRADE_ALERT_SOURCES, get_alert_type

        for source in sorted(TRADE_ALERT_SOURCES):
            msg = f"{source}|MES!|bullish|test|6000"
            assert get_alert_type(msg) == "trade", f"{source} did not route as trade"

    def test_every_context_source_routes_as_context(self):
        """Every source in CONTEXT_ALERT_SOURCES must route as 'context'."""
        from shared.alert_constants import CONTEXT_ALERT_SOURCES, get_alert_type

        for source in sorted(CONTEXT_ALERT_SOURCES):
            msg = f"{source}|MES!|data|6000"
            assert get_alert_type(msg) == "context", f"{source} did not route as context"

    def test_api_trade_sources_match_shared(self):
        """The API's TRADE_ALERT_SOURCES must stay identical to shared's.

        The API image doesn't ship apps/shared (its Dockerfile copies only
        apps/api), so the API keeps its own copy in constants.alert_sources.
        If that copy omits a source the webhook routes as 'trade', the API's
        handle_trade_alert() falls through to the unrecognized-source branch and
        logs-and-drops it — the FVGCBO incident (which, pre-fix, silently stored it
        in level_alerts for days). This parity check is the primary guard.
        """
        from constants.alert_sources import TRADE_ALERT_SOURCES as api_sources
        from shared.alert_constants import TRADE_ALERT_SOURCES as shared_sources

        assert set(api_sources) == set(shared_sources), (
            "constants.alert_sources.TRADE_ALERT_SOURCES drifted from "
            "apps/shared/alert_constants.py — every webhook-routed trade source "
            "must also be a trade source in the API or it is logged and dropped"
        )
