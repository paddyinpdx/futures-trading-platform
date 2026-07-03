"""
Tests for NWC push gating in TradeAlertTTSSubscriber.

NWC speaks on every timeframe but only PUSHES when the indicator stamps the alert
for push (metadata.push, set for TF >= 15m). The push title carries the formation
label + a human timeframe; the body carries direction + price.
"""

from datetime import datetime, timezone
from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock, patch

import pytest

from events.types import TradeAlertStoredEvent
from subscribers.price_subscriber import TradeAlertTTSSubscriber

if TYPE_CHECKING:
    from domain.types import TradeAlertMetadataDict


def _event(direction: str, price: float, metadata: dict | None) -> TradeAlertStoredEvent:
    return TradeAlertStoredEvent(
        alert_id="x",
        ticker="MNQ",
        source="NWC",
        message="NWC|...",
        direction=direction,
        price=price,
        icons="",
        timestamp=datetime.now(timezone.utc),
        metadata=cast("TradeAlertMetadataDict | None", metadata),
    )


async def _run(event: TradeAlertStoredEvent):
    """Run the subscriber with TTS suppressed; return the send_push mock."""
    with (
        patch("subscribers.price_subscriber.tts_enabled", AsyncMock(return_value=False)),
        patch("services.pushover_service.send_push", AsyncMock()) as mock_push,
    ):
        await TradeAlertTTSSubscriber().handle(event)
    return mock_push


class TestNwcPush:
    @pytest.mark.asyncio
    async def test_pushes_with_tf_and_label(self):
        meta = {"push": True, "tf": "15", "label": "large wick", "subtype": "pin"}
        mock_push = await _run(_event("bullish", 20150.25, meta))
        mock_push.assert_called_once()
        title, body = mock_push.call_args.args[0], mock_push.call_args.args[1]
        assert title == "MNQ large wick (15m)"
        assert body == "Bullish at 20150.25"

    @pytest.mark.asyncio
    async def test_no_push_without_token(self):
        # A 5m formation carries no push token → TTS only, no push.
        meta = {"tf": "5", "label": "large wick", "subtype": "pin"}
        mock_push = await _run(_event("bearish", 20100.0, meta))
        mock_push.assert_not_called()

    @pytest.mark.asyncio
    async def test_1h_tf_label(self):
        meta = {"push": True, "tf": "60", "label": "power move", "subtype": "pwr"}
        mock_push = await _run(_event("bullish", 20200.0, meta))
        title = mock_push.call_args.args[0]
        assert title == "MNQ power move (1H)"
