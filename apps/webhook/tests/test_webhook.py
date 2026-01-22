"""
Webhook robustness tests.

Tests the webhook endpoint's ability to handle malformed input.
The webhook must ALWAYS return 200 to TradingView (except for oversized messages).

Exception: Messages exceeding MAX_MESSAGE_LENGTH (4000 chars) return 400.

Run with:
    cd apps/webhook && pytest

Requires test stack running:
    docker-compose -f docker-compose.test.yml up -d
"""

import pytest
import httpx


@pytest.fixture
async def client(webhook_url):
    """Create async HTTP client using webhook_url from conftest."""
    async with httpx.AsyncClient(base_url=webhook_url, timeout=10.0) as client:
        yield client


class TestWebhookHealth:
    """Tests for webhook health endpoint."""

    @pytest.mark.asyncio
    async def test_health_check(self, client):
        """GET /health - returns status"""
        response = await client.get("/health")
        assert response.status_code == 200
        data = response.json()
        assert "status" in data
        assert "redis" in data


class TestWebhookValidInputs:
    """Tests for webhook with valid inputs."""

    @pytest.mark.asyncio
    async def test_valid_json_with_message(self, client):
        """POST /webhook/alert - valid JSON with message"""
        response = await client.post(
            "/webhook/alert", json={"message": "TEST|SPX|bullish|Test Alert|6000.00"}
        )
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_empty_message_string(self, client):
        """POST /webhook/alert - empty message string"""
        response = await client.post("/webhook/alert", json={"message": ""})
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_plain_text_body(self, client):
        """POST /webhook/alert - plain text (not JSON)"""
        response = await client.post(
            "/webhook/alert",
            content=b"TRADE|SPX|bullish|Test|6000",
            headers={"Content-Type": "text/plain"},
        )
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_unicode_characters(self, client):
        """POST /webhook/alert - unicode characters in message"""
        response = await client.post(
            "/webhook/alert", json={"message": "TRADE|SPX|bullish|信号|6000.00"}
        )
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_special_characters(self, client):
        """POST /webhook/alert - special characters"""
        response = await client.post(
            "/webhook/alert", json={"message": "TEST|SPX|<script>alert('xss')</script>"}
        )
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_newlines_in_message(self, client):
        """POST /webhook/alert - newlines in message"""
        response = await client.post(
            "/webhook/alert", json={"message": "TRADE|SPX|bullish|Signal\nwith newline"}
        )
        assert response.status_code == 200


class TestWebhookMalformedInputs:
    """Tests for webhook with malformed inputs.

    The webhook must never crash - ALL must return 200.
    """

    @pytest.mark.asyncio
    async def test_empty_body(self, client):
        """POST /webhook/alert - empty body"""
        response = await client.post(
            "/webhook/alert", content=b"", headers={"Content-Type": "application/json"}
        )
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_empty_json_object(self, client):
        """POST /webhook/alert - empty JSON object"""
        response = await client.post("/webhook/alert", json={})
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_malformed_json(self, client):
        """POST /webhook/alert - malformed JSON"""
        response = await client.post(
            "/webhook/alert",
            content=b"{not valid json}",
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_json_without_message_field(self, client):
        """POST /webhook/alert - JSON without message field"""
        response = await client.post("/webhook/alert", json={"data": "something", "type": "alert"})
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_message_is_null(self, client):
        """POST /webhook/alert - message is null"""
        response = await client.post("/webhook/alert", json={"message": None})
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_very_long_message_returns_400(self, client):
        """POST /webhook/alert - very long message (10KB) returns 400"""
        long_message = "A" * 10000
        response = await client.post("/webhook/alert", json={"message": long_message})
        assert response.status_code == 400

    @pytest.mark.asyncio
    async def test_sql_injection_in_message(self, client):
        """POST /webhook/alert - SQL injection in message"""
        response = await client.post(
            "/webhook/alert",
            json={"message": "'; DROP TABLE trades; --"},
        )
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_binary_data(self, client):
        """POST /webhook/alert - binary data"""
        response = await client.post(
            "/webhook/alert",
            content=bytes([0x00, 0x01, 0x02, 0xFF]),
            headers={"Content-Type": "application/octet-stream"},
        )
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_deeply_nested_json(self, client):
        """POST /webhook/alert - deeply nested JSON"""
        nested = {"a": {"b": {"c": {"d": {"e": "deep"}}}}}
        response = await client.post("/webhook/alert", json=nested)
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_json_array_instead_of_object(self, client):
        """POST /webhook/alert - JSON array instead of object"""
        response = await client.post(
            "/webhook/alert",
            content=b'["item1", "item2"]',
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_message_is_number(self, client):
        """POST /webhook/alert - message is a number"""
        response = await client.post("/webhook/alert", json={"message": 12345})
        assert response.status_code == 200


class TestWebhookAlertRouting:
    """Tests for alert routing to correct Redis streams."""

    @pytest.mark.asyncio
    async def test_trade_alert_queued(self, client):
        """POST /webhook/alert - trade alert routes to trade stream"""
        response = await client.post(
            "/webhook/alert",
            json={"message": "REV|SPX|Bullish|Pin Bar (75%)|6045.25"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data.get("action") == "queued"
        assert data.get("stream") == "alerts:trade"

    @pytest.mark.asyncio
    async def test_level_alert_queued(self, client):
        """POST /webhook/alert - level alert routes to level stream"""
        response = await client.post(
            "/webhook/alert",
            json={"message": "KDL|SPX|settlement:6050|prior_high:6075"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data.get("action") == "queued"
        assert data.get("stream") == "alerts:level"

    @pytest.mark.asyncio
    async def test_ma_alert_queued(self, client):
        """POST /webhook/alert - MA alert routes to level stream"""
        response = await client.post(
            "/webhook/alert",
            json={"message": "MA|SPX|5m8EMA|6048.75"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data.get("action") == "queued"
        assert data.get("stream") == "alerts:level"

    @pytest.mark.asyncio
    async def test_price_alert_queued(self, client):
        """POST /webhook/alert - PRICE alert routes to level stream"""
        response = await client.post(
            "/webhook/alert",
            json={"message": "PRICE|SPX|1m|6045.25"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data.get("action") == "queued"
        assert data.get("stream") == "alerts:level"

    @pytest.mark.asyncio
    async def test_mac_alert_queued(self, client):
        """POST /webhook/alert - MAC (golden/death cross) routes to trade stream"""
        response = await client.post(
            "/webhook/alert",
            json={"message": "MAC|SPX|bullish|Golden Cross|6000"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data.get("action") == "queued"
        assert data.get("stream") == "alerts:trade"
