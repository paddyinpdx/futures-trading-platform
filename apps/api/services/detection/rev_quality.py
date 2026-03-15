"""
REV Alert Quality Scorer

Scores REV alerts using computable candle features (not TV pattern labels
or confidence scores, which are unreliable). Used by AlertQualifierSubscriber
to decide whether a REV alert is high-quality enough to trade outside the
normal allowed window.

Features (from Phase 15D analysis, Nov 2025 – Mar 2026, N=1,174 MNQ REV alerts):

1. Signal candle range (35-75 pts sweet spot, 59-62% hit rate, +66-90 avg fav move)
2. Body ratio (0.6-0.8 or <0.4 good; >0.8 is anti-signal at 46% hit rate)
3. Prior compression (compressed prior + large signal = highest conviction)

Hard blocks:
- Range <20 & body ratio >0.7 → 35% hit rate, -38 pts avg (anti-signal)
- Body ratio >0.8 → 46% hit rate, -6.5 pts avg (trending candle, not reversal)
"""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class RevQualityResult:
    """Result of REV quality scoring."""

    score: int  # 0-100 composite score
    blocked: bool  # Hard-blocked (anti-signal pattern)
    block_reason: str | None  # Why it was blocked
    signal_range: float  # Signal candle range in points
    body_ratio: float  # Signal candle body/range ratio
    body: float  # Absolute body size in points
    avg_prior_range: float  # Average range of prior 3 bars
    range_expansion: float  # Signal range / prior 3-bar avg range


def score_rev_quality(
    signal_candle: tuple[datetime, float, float, float, float],
    prior_candles: list[tuple[datetime, float, float, float, float]],
) -> RevQualityResult:
    """Score a REV alert's quality from 5-min OHLC candle data.

    Args:
        signal_candle: The 5-min bar that contains the REV alert.
            Format: (bar_close_time, open, high, low, close)
        prior_candles: The preceding 5-min bars (most recent last).
            Used for compression analysis. Ideally 3-5 bars.

    Returns:
        RevQualityResult with score 0-100, hard block flag, and features.
    """
    _, s_open, s_high, s_low, s_close = signal_candle
    signal_range = s_high - s_low
    body = abs(s_close - s_open)
    body_ratio = body / signal_range if signal_range > 0 else 0.0

    # Prior bar compression
    if prior_candles:
        prior_ranges = [h - l for _, _, h, l, _ in prior_candles[-3:]]
        avg_prior_range = sum(prior_ranges) / len(prior_ranges) if prior_ranges else 0.0
        range_expansion = signal_range / avg_prior_range if avg_prior_range > 0 else 1.0
    else:
        avg_prior_range = 0.0
        range_expansion = 1.0

    # === Hard blocks ===
    # Small range + high body = trending tick, not reversal (35% hit, -38 pts avg)
    if signal_range < 20 and body_ratio > 0.7:
        return RevQualityResult(
            score=0,
            blocked=True,
            block_reason="small_range_high_body",
            signal_range=signal_range,
            body_ratio=body_ratio,
            body=body,
            avg_prior_range=avg_prior_range,
            range_expansion=range_expansion,
        )

    # Full-body candle = trending, not reversing (46% hit, -6.5 pts avg)
    if body_ratio > 0.8:
        return RevQualityResult(
            score=0,
            blocked=True,
            block_reason="full_body_trending",
            signal_range=signal_range,
            body_ratio=body_ratio,
            body=body,
            avg_prior_range=avg_prior_range,
            range_expansion=range_expansion,
        )

    # === Scoring ===
    score = 0

    # Signal range score (0-40 points)
    # Sweet spot: 35-75 pts (59-62% hit, +66-90 avg fav move)
    if signal_range < 10:
        score += 5
    elif signal_range < 20:
        score += 15
    elif signal_range < 35:
        score += 25
    elif signal_range < 50:
        score += 35  # 59% hit, +66 pts
    elif signal_range < 75:
        score += 40  # 62% hit, +90 pts
    elif signal_range < 100:
        score += 30  # 54% hit, +44 pts (still good but overextended)
    else:
        score += 10  # 42% hit (too extended, mean-reverts)

    # Body ratio score (0-30 points)
    # U-shaped: doji/hammer (<0.4) and strong body (0.6-0.8) are best
    if body_ratio < 0.2:
        score += 25  # Doji/hammer — strong rejection signal
    elif body_ratio < 0.4:
        score += 30  # Low body — rejection with some follow-through
    elif body_ratio < 0.6:
        score += 15  # Medium — indecisive
    elif body_ratio <= 0.8:
        score += 25  # Strong body — decisive reversal (0.6-0.8 sweet spot)
    # >0.8 already hard-blocked above

    # Range expansion score (0-30 points)
    # Expansion = signal candle breaks out of prior compression
    if range_expansion >= 2.0:
        score += 30  # Very strong expansion from compression
    elif range_expansion >= 1.5:
        score += 25  # Strong expansion
    elif range_expansion >= 1.0:
        score += 15  # Mild expansion
    elif range_expansion >= 0.5:
        score += 10  # Normal
    else:
        score += 5  # Contracted — weak signal

    return RevQualityResult(
        score=min(score, 100),
        blocked=False,
        block_reason=None,
        signal_range=signal_range,
        body_ratio=body_ratio,
        body=body,
        avg_prior_range=avg_prior_range,
        range_expansion=range_expansion,
    )


def find_signal_candle(
    candles: list[tuple[datetime, float, float, float, float]],
    alert_time: datetime,
) -> tuple[
    tuple[datetime, float, float, float, float] | None,
    list[tuple[datetime, float, float, float, float]],
]:
    """Find the 5-min candle containing the REV alert and its prior bars.

    The signal candle is the one whose bar_close_time is the first bar close
    AFTER the alert time. Prior candles are all completed bars before it.

    Args:
        candles: Pre-built 5-min OHLC candles, sorted by bar_close_time.
        alert_time: Timestamp of the REV alert.

    Returns:
        (signal_candle, prior_candles) — signal_candle is None if not found.
    """
    from bisect import bisect_right

    if not candles:
        return None, []

    # bar_close_times
    bar_times = [t for t, _, _, _, _ in candles]
    # The signal candle is the bar whose close time is >= alert_time
    # (the alert fires during the bar, bar closes after)
    idx = bisect_right(bar_times, alert_time)

    if idx >= len(candles):
        # Alert is after the last bar — use last bar as signal
        idx = len(candles) - 1

    signal = candles[idx]
    prior = candles[max(0, idx - 5) : idx]  # Up to 5 prior bars

    return signal, prior
