"""Hourly wick-alert scheduler.

At every top-of-hour (UTC) inspects the just-closed MNQ 1H candle and, when
its upper or lower wick is >= the threshold, fires a TTS announcement and a
Pri-1 Pushover notification. Nothing is written to any alert table — this is a
pure side-effect alert.

Runs the full futures session: every clock hour on a trading day (skips
weekends/holidays via the futures calendar). Thin/halt hours with too few
ticks are silently skipped.

Wick magnitude is back-adjustment-invariant (a wick is a price difference
within one candle, so the constant per-era offset cancels), so the threshold
comparison is frame-agnostic; continuous prices are used so any absolute
prices match TradingView/levels.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from constants.market import (
    TIMEZONE_PT,
    WICK_ALERT_THRESHOLD_POINTS,
    WICK_ALERT_TICKER,
)
from services.price_fetch_service import get_price_fetch_service
from services.pushover_service import send_push
from services.tts_service import announce
from utils.indicators import build_candles_ohlc_from_ticks, evaluate_wick
from utils.instruments import is_trading_day
from utils.logger import log_debug, log_error
from utils.time import to_pt, trading_date_for
from utils.tts_formatters import format_wick_alert_for_push, format_wick_alert_for_tts


def _seconds_to_next_hour(now: datetime) -> float:
    nxt = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    return max(1.0, (nxt - now).total_seconds())


async def wick_alert_scheduler() -> None:
    """Fire the hourly wick alert on every top-of-hour boundary (UTC)."""
    while True:
        try:
            await asyncio.sleep(_seconds_to_next_hour(datetime.now(timezone.utc)))
            hour_end = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
            hour_start = hour_end - timedelta(hours=1)

            is_tday, _ = is_trading_day(
                trading_date_for(hour_start), WICK_ALERT_TICKER, include_extended=True
            )
            if not is_tday:
                continue

            pfs = get_price_fetch_service()
            if pfs is None:
                continue

            prices = await pfs.get_continuous_prices(
                WICK_ALERT_TICKER, to_pt(hour_start).date(), TIMEZONE_PT
            )
            candles = build_candles_ohlc_from_ticks(prices, 60)
            candle = next((c for c in candles if c[0] == hour_end), None)
            if candle is None:
                log_debug(f"wick_alert: no candle for {hour_start:%Y-%m-%d %H:%M UTC}")
                continue

            _, open_p, high, low, close = candle
            alert = evaluate_wick(open_p, high, low, close, WICK_ALERT_THRESHOLD_POINTS)
            if alert is None:
                continue

            announce(format_wick_alert_for_tts(alert), icons="🪝")
            title, body = format_wick_alert_for_push(alert)
            await send_push(title, body, channel="alerts", priority=1)
            log_debug(f"wick_alert fired: {alert}")

        except Exception as e:  # noqa: BLE001 - scheduler loop boundary
            log_error(f"wick_alert_scheduler tick failed: {e}")
            await asyncio.sleep(30)
