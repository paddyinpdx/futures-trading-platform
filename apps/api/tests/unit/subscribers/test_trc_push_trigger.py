"""
Tests for TRC push gating by trigger in TradeAlertTTSSubscriber.

The TRC payload carries a `trigger` discriminator: "initial" (the regime flip)
or "re-entry" (an emergence re-fire in the active bias direction). Only the
initial flip sends a Priority-1 push; re-entries are lower-conviction and stay
TTS + Alerts-page only — they must NOT buzz the phone.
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
        source="TRC",
        message="TRC|...",
        direction=direction,
        price=price,
        icons="",
        timestamp=datetime.now(timezone.utc),
        metadata=cast("TradeAlertMetadataDict | None", metadata),
    )


async def _run(event: TradeAlertStoredEvent) -> AsyncMock:
    """Run the subscriber with TTS suppressed; return the send_push mock."""
    with (
        patch("subscribers.price_subscriber.tts_enabled", AsyncMock(return_value=False)),
        patch("subscribers.price_subscriber.send_push", AsyncMock()) as mock_push,
    ):
        await TradeAlertTTSSubscriber().handle(event)
    return mock_push


class TestTrcPushTrigger:
    @pytest.mark.asyncio
    async def test_initial_flip_pushes_p1(self):
        push = await _run(_event("bullish", 21000.0, {"trigger": "initial"}))
        push.assert_called_once()
        _args, kwargs = push.call_args
        assert kwargs["priority"] == 1
        assert kwargs["channel"] == "alerts"

    @pytest.mark.asyncio
    async def test_missing_trigger_pushes(self):
        # Pre-trigger payloads (no trigger field) read as the regime change → push.
        push = await _run(_event("bearish", 21000.0, None))
        push.assert_called_once()
        assert push.call_args.kwargs["priority"] == 1

    @pytest.mark.asyncio
    async def test_reentry_does_not_push(self):
        push = await _run(_event("bullish", 21000.0, {"trigger": "re-entry"}))
        push.assert_not_called()
