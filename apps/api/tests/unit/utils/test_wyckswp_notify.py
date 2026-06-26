"""
Unit tests for WYCKSWP TTS/push formatting.

WYCKSWP always pushes at P0 (operator preference: never an Apple-Watch buzz) —
handled directly in the alert handler, so there's no per-TF priority here. TTS
phrase: "{Bullish|Bearish} {formation}, {tf-spoken}."
"""

from utils.tts_formatters import (
    format_wyckswp_for_push,
    format_wyckswp_for_tts,
)


class TestWyckswpTts:
    def test_bullish_spring_5m(self):
        assert (
            format_wyckswp_for_tts("MNQ", "bullish", "spring", "5", 25490.0)
            == "MNQ five minute Bullish spring at 25490.00."
        )

    def test_bearish_upthrust_1h(self):
        assert (
            format_wyckswp_for_tts("MNQ", "bearish", "upthrust", "60", 25490.0)
            == "MNQ one hour Bearish upthrust at 25490.00."
        )

    def test_terminal_is_direction_disambiguated(self):
        # A terminal is a shakeout on the long side, an upthrust on the short side.
        assert (
            format_wyckswp_for_tts("MNQ", "bullish", "terminal", "30", 25490.0)
            == "MNQ thirty minute Bullish terminal shakeout at 25490.00."
        )
        assert (
            format_wyckswp_for_tts("MNQ", "bearish", "terminal", "240", 25490.0)
            == "MNQ four hour Bearish terminal upthrust at 25490.00."
        )

    def test_long_direction_token_treated_as_bullish(self):
        assert (
            format_wyckswp_for_tts("MNQ", "long", "spring", "15", 25490.0)
            == "MNQ fifteen minute Bullish spring at 25490.00."
        )

    def test_unknown_tf_drops_the_timeframe_clause(self):
        assert (
            format_wyckswp_for_tts("MNQ", "bullish", "spring", None, 25490.0)
            == "MNQ Bullish spring at 25490.00."
        )


class TestWyckswpPush:
    def test_title_and_body(self):
        title, body = format_wyckswp_for_push("MNQ", "short", "terminal", "60", 24110.0, 24150.0)
        assert title == "Terminal Upthrust 1H — MNQ"
        assert body == "MNQ one hour Bearish terminal upthrust at 24110.00. Level 24150.00."

    def test_body_without_level(self):
        _, body = format_wyckswp_for_push("MNQ", "long", "spring", "5", 24120.0, None)
        assert body == "MNQ five minute Bullish spring at 24120.00."

    def test_title_without_tf(self):
        title, _ = format_wyckswp_for_push("MNQ", "long", "spring", None, 24120.0, None)
        assert title == "Spring — MNQ"
