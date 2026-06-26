"""
Unit tests for WYCKSWP TTS formatting.

WYCKSWP is TTS-only — no push (operator preference). The only notification it
produces is the spoken phrase: "{Bullish|Bearish} {formation}, {tf-spoken}."
"""

from utils.tts_formatters import format_wyckswp_for_tts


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
