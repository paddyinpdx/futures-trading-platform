"""
Unit tests for REV alert quality scorer.

Tests the scoring logic using computable candle features (range, body ratio,
prior compression). No dependency on TV pattern labels or confidence scores.
"""

from datetime import datetime

import pytz

from services.detection.rev_quality import (
    find_signal_candle,
    score_rev_quality,
)

PT = pytz.timezone("US/Pacific")


def _candle(
    hour: int,
    minute: int,
    open_: float,
    high: float,
    low: float,
    close: float,
) -> tuple[datetime, float, float, float, float]:
    """Helper to create a 5-min candle tuple."""
    return (PT.localize(datetime(2026, 1, 5, hour, minute, 0)), open_, high, low, close)


# === Standard prior bars for compression tests ===
# 3 bars with ~20pt range each (avg_prior_range = 20)
_NORMAL_PRIOR = [
    _candle(7, 0, 100, 120, 100, 110),  # range=20
    _candle(7, 5, 110, 130, 110, 120),  # range=20
    _candle(7, 10, 120, 140, 120, 130),  # range=20
]

# 3 bars with ~10pt range (compressed)
_COMPRESSED_PRIOR = [
    _candle(7, 0, 100, 110, 100, 105),  # range=10
    _candle(7, 5, 105, 115, 105, 110),  # range=10
    _candle(7, 10, 110, 120, 110, 115),  # range=10
]


class TestHardBlocks:
    """Hard block conditions that should always return score=0, blocked=True."""

    def test_small_range_high_body_blocked(self):
        """Range <20 & body ratio >0.7 is a hard block (35% hit rate anti-signal)."""
        # Range=15, body=12, body_ratio=0.8
        signal = _candle(7, 15, 100, 115, 100, 112)
        result = score_rev_quality(signal, _NORMAL_PRIOR)
        assert result.blocked
        assert result.block_reason == "small_range_high_body"
        assert result.score == 0

    def test_full_body_trending_blocked(self):
        """Body ratio >0.8 is a hard block (46% hit rate, trending candle)."""
        # Range=50, body=45, body_ratio=0.9
        signal = _candle(7, 15, 100, 150, 100, 145)
        result = score_rev_quality(signal, _NORMAL_PRIOR)
        assert result.blocked
        assert result.block_reason == "full_body_trending"
        assert result.score == 0

    def test_small_range_low_body_not_blocked(self):
        """Range <20 but body ratio <0.7 is NOT blocked (doji/hammer OK)."""
        # Range=15, body=5, body_ratio=0.33
        signal = _candle(7, 15, 100, 115, 100, 105)
        result = score_rev_quality(signal, _NORMAL_PRIOR)
        assert not result.blocked

    def test_large_range_high_body_not_blocked(self):
        """Range >=20 with body ratio 0.7-0.8 is NOT blocked (strong reversal)."""
        # Range=50, body=37.5, body_ratio=0.75
        signal = _candle(7, 15, 100, 150, 100, 137.5)
        result = score_rev_quality(signal, _NORMAL_PRIOR)
        assert not result.blocked


class TestScoring:
    """Score computation for non-blocked alerts."""

    def test_sweet_spot_scores_high(self):
        """Range 50-75, body ratio 0.6-0.8, expanded = highest score."""
        # Range=60, body=42, body_ratio=0.7, expansion=3.0 (60/20)
        signal = _candle(7, 15, 100, 160, 100, 142)
        result = score_rev_quality(signal, _NORMAL_PRIOR)
        assert not result.blocked
        assert result.score >= 85  # 40 (range) + 25 (body) + 30 (expansion)

    def test_small_weak_scores_low(self):
        """Range <10, medium body, contracted = lowest non-blocked score."""
        # Range=8, body=3, body_ratio=0.375, expansion=0.4 (8/20)
        signal = _candle(7, 15, 100, 108, 100, 103)
        result = score_rev_quality(signal, _NORMAL_PRIOR)
        assert not result.blocked
        assert result.score <= 40

    def test_doji_hammer_scores_well(self):
        """Low body ratio (<0.2) with decent range scores well."""
        # Range=40, body=4, body_ratio=0.1 (doji), expansion=2.0
        signal = _candle(7, 15, 100, 140, 100, 104)
        result = score_rev_quality(signal, _NORMAL_PRIOR)
        assert not result.blocked
        assert result.score >= 70  # 25 (range) + 25 (doji) + 25 (expansion 2x)

    def test_compression_breakout_highest(self):
        """Compressed prior + large signal candle = highest conviction."""
        # Range=60, body=30, body_ratio=0.5, expansion=6.0 (60/10)
        signal = _candle(7, 15, 100, 160, 100, 130)
        result = score_rev_quality(signal, _COMPRESSED_PRIOR)
        assert not result.blocked
        assert result.range_expansion >= 5.0
        assert result.score >= 75

    def test_overextended_scores_lower(self):
        """Range >100 is overextended — lower score despite big candle."""
        # Range=120, body=60, body_ratio=0.5, expansion=6.0
        signal = _candle(7, 15, 100, 220, 100, 160)
        result = score_rev_quality(signal, _NORMAL_PRIOR)
        assert not result.blocked
        # Range score drops to 10 for >100
        assert result.score < 60


class TestFeatures:
    """Feature computation correctness."""

    def test_all_fields_populated(self):
        """Result contains all computed fields."""
        signal = _candle(7, 15, 100, 150, 100, 130)
        result = score_rev_quality(signal, _NORMAL_PRIOR)
        assert result.signal_range == 50.0
        assert result.body == 30.0
        assert abs(result.body_ratio - 0.6) < 0.01
        assert result.avg_prior_range == 20.0
        assert result.range_expansion == 2.5

    def test_range_computation(self):
        """Signal range = high - low."""
        signal = _candle(7, 15, 100, 160, 95, 130)
        result = score_rev_quality(signal, [])
        assert result.signal_range == 65.0

    def test_body_ratio_computation(self):
        """Body ratio = abs(close - open) / range."""
        # open=100, close=140, range=50
        signal = _candle(7, 15, 100, 150, 100, 140)
        result = score_rev_quality(signal, [])
        assert abs(result.body_ratio - 0.8) < 0.01

    def test_no_prior_candles(self):
        """Works with empty prior candles (expansion defaults to 1.0)."""
        signal = _candle(7, 15, 100, 150, 100, 130)
        result = score_rev_quality(signal, [])
        assert result.range_expansion == 1.0
        assert not result.blocked


class TestFindSignalCandle:
    """Tests for find_signal_candle helper."""

    def test_finds_correct_candle(self):
        """Alert at 07:12 maps to bar closing at 07:15."""
        candles = [
            _candle(7, 5, 100, 110, 100, 105),
            _candle(7, 10, 105, 115, 105, 110),
            _candle(7, 15, 110, 120, 108, 118),
        ]
        alert_time = PT.localize(datetime(2026, 1, 5, 7, 12, 0))
        signal, prior = find_signal_candle(candles, alert_time)
        assert signal is not None
        assert signal[0] == candles[2][0]  # 07:15 bar
        assert len(prior) == 2  # 07:05 and 07:10 bars

    def test_alert_at_bar_boundary(self):
        """Alert exactly at bar close time gets the next bar."""
        candles = [
            _candle(7, 5, 100, 110, 100, 105),
            _candle(7, 10, 105, 115, 105, 110),
        ]
        alert_time = PT.localize(datetime(2026, 1, 5, 7, 5, 0))
        signal, prior = find_signal_candle(candles, alert_time)
        assert signal is not None
        assert signal[0] == candles[1][0]  # 07:10 bar (next bar)

    def test_alert_after_all_candles(self):
        """Alert after last candle uses last candle as signal."""
        candles = [
            _candle(7, 5, 100, 110, 100, 105),
            _candle(7, 10, 105, 115, 105, 110),
        ]
        alert_time = PT.localize(datetime(2026, 1, 5, 8, 0, 0))
        signal, prior = find_signal_candle(candles, alert_time)
        assert signal is not None
        assert signal[0] == candles[1][0]  # Last bar

    def test_empty_candles(self):
        """Empty candle list returns None."""
        alert_time = PT.localize(datetime(2026, 1, 5, 7, 12, 0))
        signal, prior = find_signal_candle([], alert_time)
        assert signal is None
        assert prior == []

    def test_prior_candles_limited_to_5(self):
        """Prior candles are capped at 5 most recent."""
        candles = [_candle(7, i * 5, 100, 110, 100, 105) for i in range(10)]
        alert_time = PT.localize(datetime(2026, 1, 5, 7, 47, 0))
        signal, prior = find_signal_candle(candles, alert_time)
        assert signal is not None
        assert len(prior) == 5
