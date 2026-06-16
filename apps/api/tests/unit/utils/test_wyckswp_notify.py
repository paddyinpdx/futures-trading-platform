"""
Unit tests for WYCKSWP TTS/push formatting + per-timeframe push priority.

Push priority by detecting TF (owner decision): 5m/15m = 0 (normal),
30m/1H/4H = 1 (high). TTS phrase: "{Bullish|Bearish} {formation}, {tf-spoken}."
"""

import pytest

from utils.tts_formatters import (
    WYCKSWP_PUSH_PRIORITY,
    format_wyckswp_for_push,
    format_wyckswp_for_tts,
    wyckswp_push_priority,
)


class TestWyckswpPushPriority:
    @pytest.mark.parametrize(
        ("tf", "expected"),
        [("5", 0), ("15", 0), ("30", 1), ("60", 1), ("240", 1)],
    )
    def test_priority_by_tf(self, tf, expected):
        assert wyckswp_push_priority(tf) == expected

    def test_unknown_or_missing_tf_defaults_to_normal(self):
        assert wyckswp_push_priority(None) == 0
        assert wyckswp_push_priority("7") == 0

    def test_map_covers_all_five_timeframes(self):
        assert set(WYCKSWP_PUSH_PRIORITY) == {"5", "15", "30", "60", "240"}


class TestWyckswpTts:
    def test_bullish_spring_5m(self):
        assert format_wyckswp_for_tts("bullish", "spring", "5") == "Bullish spring, five minute."

    def test_bearish_upthrust_1h(self):
        assert format_wyckswp_for_tts("bearish", "upthrust", "60") == "Bearish upthrust, one hour."

    def test_terminal_is_direction_disambiguated(self):
        # A terminal is a shakeout on the long side, an upthrust on the short side.
        assert (
            format_wyckswp_for_tts("bullish", "terminal", "30")
            == "Bullish terminal shakeout, thirty minute."
        )
        assert (
            format_wyckswp_for_tts("bearish", "terminal", "240")
            == "Bearish terminal upthrust, four hour."
        )

    def test_long_direction_token_treated_as_bullish(self):
        assert format_wyckswp_for_tts("long", "spring", "15") == "Bullish spring, fifteen minute."

    def test_unknown_tf_drops_the_timeframe_clause(self):
        assert format_wyckswp_for_tts("bullish", "spring", None) == "Bullish spring."


class TestWyckswpPush:
    def test_title_and_body(self):
        title, body = format_wyckswp_for_push("MNQ", "short", "terminal", "60", 24110.0, 24150.0)
        assert title == "Terminal Upthrust 1H — MNQ"
        assert body == "Bearish terminal upthrust, one hour. Level 24150.00."

    def test_body_without_level(self):
        _, body = format_wyckswp_for_push("MNQ", "long", "spring", "5", 24120.0, None)
        assert body == "Bullish spring, five minute."

    def test_title_without_tf(self):
        title, _ = format_wyckswp_for_push("MNQ", "long", "spring", None, 24120.0, None)
        assert title == "Spring — MNQ"
