"""
Webhook robustness tests.

Tests the webhook endpoint's ability to handle malformed input.
Per CLAUDE.md: "The webhook must never crash." - it must ALWAYS return 200.

Exception: Messages exceeding MAX_WEBHOOK_MESSAGE_LENGTH (200 chars) return 400.
"""

import pytest


class TestWebhookValidInputs:
    """Tests for webhook with valid inputs."""

    @pytest.mark.asyncio
    async def test_valid_json_payload(self, client):
        """POST /webhook/alert - valid JSON with message"""
        response = await client.post(
            "/webhook/alert", json={"message": "TEST|SPX|bullish|Test Alert|6000.00"}
        )
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_empty_message(self, client):
        """POST /webhook/alert - empty message string"""
        response = await client.post("/webhook/alert", json={"message": ""})
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_plain_text_body(self, client):
        """POST /webhook/alert - plain text (not JSON)"""
        response = await client.post(
            "/webhook/alert",
            content=b"TRADE|SPX|bullish|Signal|6000",
            headers={"Content-Type": "text/plain"},
        )
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_unicode_message(self, client):
        """POST /webhook/alert - unicode characters in message"""
        response = await client.post(
            "/webhook/alert", json={"message": "TRADE|SPX|bullish|信号|6000.00 🚀"}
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

    Per CLAUDE.md: "The webhook must never crash" - ALL must return 200.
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
            content=b'{"message": "test"',  # Missing closing brace
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_missing_message_field(self, client):
        """POST /webhook/alert - JSON without message field"""
        response = await client.post("/webhook/alert", json={"data": "something", "type": "alert"})
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_null_message(self, client):
        """POST /webhook/alert - message is null"""
        response = await client.post("/webhook/alert", json={"message": None})
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_very_long_message(self, client):
        """POST /webhook/alert - very long message (10KB) returns 400"""
        long_message = "A" * 10240
        response = await client.post("/webhook/alert", json={"message": long_message})
        assert response.status_code == 400
        data = response.json()
        assert "exceeds maximum length" in data["error"]

    @pytest.mark.asyncio
    async def test_sql_injection_attempt(self, client):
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
            content=b"\x00\x01\x02\x03\xff\xfe",
            headers={"Content-Type": "application/octet-stream"},
        )
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_nested_json(self, client):
        """POST /webhook/alert - deeply nested JSON"""
        nested = {"level1": {"level2": {"level3": {"message": "deep"}}}}
        response = await client.post("/webhook/alert", json=nested)
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_array_instead_of_object(self, client):
        """POST /webhook/alert - JSON array instead of object"""
        response = await client.post(
            "/webhook/alert",
            content=b'["item1", "item2"]',
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_numeric_message(self, client):
        """POST /webhook/alert - message is a number"""
        response = await client.post("/webhook/alert", json={"message": 12345})
        assert response.status_code == 200


class TestWebhookAlertParsing:
    """Tests for specific alert format handling."""

    @pytest.mark.asyncio
    async def test_trade_alert_format(self, client):
        """POST /webhook/alert - standard trade alert format

        Uses MES1 instead of SPX to avoid RTH validation during test runs.
        """
        response = await client.post(
            "/webhook/alert",
            json={"message": "REV|MES1!|bullish|Pin Bar (75%)|6005.25"},
        )
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_level_alert_format(self, client):
        """POST /webhook/alert - key level alert format"""
        response = await client.post(
            "/webhook/alert",
            json={"message": "KDL|MES1!|PrevHigh|6050.00"},
        )
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_ma_alert_format(self, client):
        """POST /webhook/alert - moving average alert format"""
        response = await client.post(
            "/webhook/alert",
            json={"message": "MA|MES1!|5m8EMA|6048.75"},
        )
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_price_alert_format(self, client):
        """POST /webhook/alert - price update format"""
        response = await client.post(
            "/webhook/alert",
            json={"message": "PRICE|SPX|6000.50"},
        )
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_invalid_alert_format(self, client):
        """POST /webhook/alert - unrecognized format"""
        response = await client.post(
            "/webhook/alert",
            json={"message": "UNKNOWN_FORMAT|data|here"},
        )
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_partial_alert_format(self, client):
        """POST /webhook/alert - incomplete pipe-delimited format

        Uses MES1 instead of SPX to avoid RTH validation during test runs.
        """
        response = await client.post(
            "/webhook/alert",
            json={"message": "REV|MES1!"},  # Missing fields
        )
        assert response.status_code == 200
