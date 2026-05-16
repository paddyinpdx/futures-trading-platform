"""Candle-close narrative TTS scheduler.

Fires a TTS heads-up at every 5-minute boundary (wall clock) so the
operator can update their narrative and use levels as checkpoints. When
the boundary also coincides with a higher-TF close (15m, 1H, 4H) the
message lists every aligned timeframe.

Higher-TF boundaries are computed in UTC to match TradingView's default
futures alignment (UTC midnight anchors). All four timeframes share the
same UTC anchor: minute=0 → 1H close; minute=0 + hour%4==0 → 4H close.

Gated entirely by the `tts_candle_close_narrative` preference toggle.
Defaults to OFF — the operator opts in via the TTS Announcements modal.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from services.tts_preferences import tts_enabled
from services.tts_service import announce
from utils.logger import log_debug, log_error
from utils.tts_formatters import (
    aligned_candle_close_timeframes,
    format_candle_close_narrative_for_tts,
)


def _seconds_to_next_5m_boundary(now: datetime) -> float:
    """Seconds from `now` to the next wall-clock 5m boundary (UTC)."""
    next_minute = (now.minute // 5 + 1) * 5
    if next_minute >= 60:
        next_boundary = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    else:
        next_boundary = now.replace(minute=next_minute, second=0, microsecond=0)
    return max(1.0, (next_boundary - now).total_seconds())


async def candle_close_scheduler() -> None:
    """Fire candle-close TTS on every 5m wall-clock boundary.

    Sleeps directly to the next boundary instead of polling — at most
    one wake-up per 5 minutes when the toggle is off, one wake-up + one
    announce when on.
    """
    while True:
        try:
            await asyncio.sleep(_seconds_to_next_5m_boundary(datetime.now(timezone.utc)))
            now = datetime.now(timezone.utc)

            if await tts_enabled("tts_candle_close_narrative"):
                timeframes = aligned_candle_close_timeframes(now)
                message = format_candle_close_narrative_for_tts(timeframes)
                log_debug(
                    f"Candle-close TTS: tfs={timeframes} at {now.strftime('%Y-%m-%d %H:%M:%S UTC')}"
                )
                announce(message, icons="🕒")

        except Exception as e:  # noqa: BLE001 - scheduler loop boundary
            log_error(f"candle_close_scheduler tick failed: {e}")
            # Back off briefly so a persistent error doesn't tight-loop.
            await asyncio.sleep(30)
