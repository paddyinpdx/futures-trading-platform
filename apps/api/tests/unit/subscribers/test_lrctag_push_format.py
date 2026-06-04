"""
Tests for LRCTAG / HTFPVTSWP push formatting in TradeAlertTTSSubscriber.

Both sources are dual-shaped: the raw tag/sweep carries flat metadata, while
the confirmed reversal nests everything under `htf_mean_reversion`. The push
handler must read whichever shape is present so the confirmed reversal stops
rendering every field as "?" (the prod bug from the 6/4 screenshot), and the σ
multiplier is dropped in favour of the upper/lower band side.
"""

from datetime import datetime, timezone
from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock, patch

import pytest

from events.types import TradeAlertStoredEvent
from subscribers.price_subscriber import TradeAlertTTSSubscriber

if TYPE_CHECKING:
    from domain.types import TradeAlertMetadataDict


def _event(
    source: str, direction: str, price: float, metadata: dict | None
) -> TradeAlertStoredEvent:
    return TradeAlertStoredEvent(
        alert_id="x",
        ticker="MNQ",
        source=source,
        message=f"{source}|...",
        direction=direction,
        price=price,
        icons="",
        timestamp=datetime.now(timezone.utc),
        metadata=cast("TradeAlertMetadataDict | None", metadata),
    )


async def _capture_push(event: TradeAlertStoredEvent) -> tuple[str, str]:
    """Run the subscriber with TTS suppressed and return (title, body)."""
    with (
        patch("subscribers.price_subscriber.tts_enabled", AsyncMock(return_value=False)),
        patch("subscribers.price_subscriber.send_push", AsyncMock()) as mock_push,
    ):
        await TradeAlertTTSSubscriber().handle(event)
    mock_push.assert_called_once()
    args, kwargs = mock_push.call_args
    return args[0], args[1]


class TestLrctagPush:
    @pytest.mark.asyncio
    async def test_raw_tag_renders_side_and_slope_no_sigma(self):
        meta = {"side": "lower", "slope_dir": "bull", "trigger_mult": 3.0}
        title, body = await _capture_push(_event("LRCTAG", "bullish", 30192.07, meta))
        assert title == "MNQ LRC lower band tag at 30192.07"
        assert body == "bull channel"
        assert "σ" not in title and "σ" not in body

    @pytest.mark.asyncio
    async def test_confirmed_reversal_reads_nested_metadata(self):
        meta = {"htf_mean_reversion": {"side": "lower", "slope_dir": "bull"}}
        title, body = await _capture_push(_event("LRCTAG", "bullish", 30276.50, meta))
        assert title == "MNQ LRC lower band reversal at 30276.50"
        assert body == "bull channel"
        assert "?" not in title and "?" not in body

    @pytest.mark.asyncio
    async def test_side_falls_back_to_direction_when_missing(self):
        title, _ = await _capture_push(_event("LRCTAG", "bearish", 30000.0, None))
        assert "upper band" in title


class TestHtfpvtswpPush:
    @pytest.mark.asyncio
    async def test_raw_sweep_renders_tf(self):
        meta = {"chart_tf": "4H"}
        title, body = await _capture_push(_event("HTFPVTSWP", "bullish", 30100.0, meta))
        assert title == "MNQ HTF pivot sweep — 4H low at 30100.00"
        assert body == "Bull setup (HTF low taken)"

    @pytest.mark.asyncio
    async def test_confirmed_reversal_reads_nested_tf(self):
        meta = {"htf_mean_reversion": {"chart_tf": "1H"}}
        title, _ = await _capture_push(_event("HTFPVTSWP", "bearish", 30200.0, meta))
        assert title == "MNQ HTF pivot reversal — 1H high at 30200.00"

    @pytest.mark.asyncio
    async def test_missing_tf_omits_label(self):
        title, _ = await _capture_push(_event("HTFPVTSWP", "bullish", 30100.0, None))
        assert title == "MNQ HTF pivot sweep — low at 30100.00"
