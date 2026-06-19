"""
Unit tests for QM (quasimodo) TTS/push formatting + per-timeframe push priority.

Mirror of the WYCKSWP wiring: push priority by detecting TF (5m/15m = 0 normal,
30m/1H/4H = 1 high). Spoken phrase carries ticker + TF + price (owner rule for
multi-TF sources) — "{ticker} {tf-spoken} {Bullish|Bearish} Quasimodo at {price}."
— the subtype and trigger stay in the stored payload, not the notification.
"""

import pytest

from utils.tts_formatters import (
    QM_PUSH_PRIORITY,
    format_qm_for_push,
    format_qm_for_tts,
    qm_push_priority,
)


class TestQmPushPriority:
    @pytest.mark.parametrize(
        ("tf", "expected"),
        [("5", 0), ("15", 0), ("30", 1), ("60", 1), ("240", 1)],
    )
    def test_priority_by_tf(self, tf, expected):
        assert qm_push_priority(tf) == expected

    def test_unknown_or_missing_tf_defaults_to_normal(self):
        assert qm_push_priority(None) == 0
        assert qm_push_priority("7") == 0

    def test_map_covers_all_five_timeframes(self):
        assert set(QM_PUSH_PRIORITY) == {"5", "15", "30", "60", "240"}

    def test_map_matches_wyckswp(self):
        """QM mirrors WYCKSWP's per-TF priority by design."""
        from utils.tts_formatters import WYCKSWP_PUSH_PRIORITY

        assert QM_PUSH_PRIORITY == WYCKSWP_PUSH_PRIORITY


class TestQmTts:
    def test_bullish_5m(self):
        assert (
            format_qm_for_tts("MNQ", "bullish", "5", 25490.0)
            == "MNQ five minute Bullish Quasimodo at 25490.00."
        )

    def test_bearish_1h(self):
        assert (
            format_qm_for_tts("MNQ", "bearish", "60", 25490.0)
            == "MNQ one hour Bearish Quasimodo at 25490.00."
        )

    def test_long_direction_token_treated_as_bullish(self):
        assert (
            format_qm_for_tts("MNQ", "long", "15", 25490.0)
            == "MNQ fifteen minute Bullish Quasimodo at 25490.00."
        )

    def test_unknown_tf_drops_the_timeframe_clause(self):
        assert (
            format_qm_for_tts("MNQ", "bullish", None, 25490.0)
            == "MNQ Bullish Quasimodo at 25490.00."
        )

    def test_missing_price_drops_the_price_clause(self):
        assert (
            format_qm_for_tts("MNQ", "bullish", "5", None) == "MNQ five minute Bullish Quasimodo."
        )

    def test_continuous_ticker_suffix_stripped_for_speech(self):
        assert (
            format_qm_for_tts("MNQ1!", "bearish", "5", 25490.0)
            == "MNQ five minute Bearish Quasimodo at 25490.00."
        )


class TestQmPush:
    def test_title_and_body(self):
        title, body = format_qm_for_push("MNQ", "short", "60", 24110.0, 24150.0)
        assert title == "Quasimodo 1H — MNQ"
        assert body == "MNQ one hour Bearish Quasimodo at 24110.00. Level 24150.00."

    def test_body_without_level(self):
        _, body = format_qm_for_push("MNQ", "long", "5", 24120.0, None)
        assert body == "MNQ five minute Bullish Quasimodo at 24120.00."

    def test_title_without_tf(self):
        title, _ = format_qm_for_push("MNQ", "long", None, 24120.0, None)
        assert title == "Quasimodo — MNQ"
