"""Candle-close narrative TTS scheduler.

Fires a TTS heads-up on candle-close boundaries (wall clock) so the
operator can update their narrative and use levels as checkpoints. When
a boundary coincides with a higher-TF close (15m, 1H, 4H) the message
lists every aligned timeframe. The `candle_narrative_min_tf` preference
sets the finest TF announced — that TF and coarser fire, finer boundaries
are silenced (e.g. 15m → 15m/1H/4H, never a bare 5m).

Higher-TF boundaries are computed in UTC to match TradingView's default
futures alignment (UTC midnight anchors). All four timeframes share the
same UTC anchor: minute=0 → 1H close; minute=0 + hour%4==0 → 4H close.

Gated by the `tts_candle_close_narrative` preference toggle AND a
fixed PT active window (06:15–12:45 PT, inclusive) on NYSE trading days
only — weekends and holidays are silently skipped.

Defaults to OFF — the operator opts in via the TTS Announcements modal.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from services.notification_preferences import get_notification_preferences, tts_enabled
from services.tts_service import announce
from utils.instruments import is_trading_day
from utils.logger import log_debug, log_error
from utils.time import to_pt
from utils.tts_formatters import (
    aligned_candle_close_timeframes,
    format_candle_close_narrative_for_tts,
)

_ACTIVE_START = "06:15"
_ACTIVE_END = "12:45"

# Coarseness rank — a boundary announces only when it closes a TF at least this coarse.
_TF_RANK = {"5m": 0, "15m": 1, "1h": 2, "4h": 3}


async def _min_tf_rank() -> int:
    prefs = get_notification_preferences()
    if prefs is None:
        return 0
    cfg = await prefs.config()
    return _TF_RANK[cfg.candle_narrative_min_tf]


def _next_5m_boundary(now: datetime) -> datetime:
    """The next strictly-future wall-clock 5m boundary at or after `now` (UTC)."""
    next_minute = (now.minute // 5 + 1) * 5
    if next_minute >= 60:
        return now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    return now.replace(minute=next_minute, second=0, microsecond=0)


def _seconds_to_next_5m_boundary(now: datetime) -> float:
    """Seconds from `now` to the next wall-clock 5m boundary (UTC)."""
    return max(1.0, (_next_5m_boundary(now) - now).total_seconds())


async def candle_close_scheduler() -> None:
    """Fire candle-close TTS once per 5m wall-clock boundary.

    Sleeps directly to the next boundary instead of polling — at most
    one wake-up per 5 minutes when the toggle is off, one wake-up + one
    announce when on.

    Everything (window check, alignment, message) is derived from the
    INTENDED boundary timestamp, never the post-wake clock. asyncio.sleep
    can return a hair early, and a raw `now` reading of 07:29:59 would both
    mis-align (minute 29 → bare "5m" instead of "5m + 15m") and let the
    floored 1s re-sleep fire the boundary a second time. Keying off the
    boundary + a last-fired guard makes each boundary announce exactly once.
    """
    last_boundary: datetime | None = None
    while True:
        try:
            now = datetime.now(timezone.utc)
            boundary = _next_5m_boundary(now)
            await asyncio.sleep(max(1.0, (boundary - now).total_seconds()))
            if boundary == last_boundary:
                continue
            last_boundary = boundary

            now_pt = to_pt(boundary)
            hh_mm_pt = now_pt.strftime("%H:%M")
            in_window = _ACTIVE_START <= hh_mm_pt <= _ACTIVE_END
            is_tday, _ = is_trading_day(now_pt.date(), "SPX")

            if in_window and is_tday and await tts_enabled("market.candle_narrative"):
                min_rank = await _min_tf_rank()
                timeframes = [
                    tf
                    for tf in aligned_candle_close_timeframes(boundary)
                    if _TF_RANK[tf.lower()] >= min_rank
                ]
                if timeframes:
                    message = format_candle_close_narrative_for_tts(timeframes)
                    log_debug(
                        f"Candle-close TTS: tfs={timeframes} at "
                        f"{boundary.strftime('%Y-%m-%d %H:%M:%S UTC')}"
                    )
                    announce(message, icons="🕒")

        except Exception as e:  # noqa: BLE001 - scheduler loop boundary
            log_error(f"candle_close_scheduler tick failed: {e}")
            # Back off briefly so a persistent error doesn't tight-loop.
            await asyncio.sleep(30)
