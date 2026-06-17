"""
Unit tests for QM (quasimodo) TTS/push formatting + per-timeframe push priority.

Mirror of the WYCKSWP wiring: push priority by detecting TF (5m/15m = 0 normal,
30m/1H/4H = 1 high). Spoken phrase is deliberately minimal (owner decision) —
"{Bullish|Bearish} Quasimodo, {tf-spoken}." — the qm/deep subtype and
break/retrace trigger stay in the stored payload, not the notification.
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
        assert format_qm_for_tts("bullish", "5") == "Bullish Quasimodo, five minute."

    def test_bearish_1h(self):
        assert format_qm_for_tts("bearish", "60") == "Bearish Quasimodo, one hour."

    def test_long_direction_token_treated_as_bullish(self):
        assert format_qm_for_tts("long", "15") == "Bullish Quasimodo, fifteen minute."

    def test_unknown_tf_drops_the_timeframe_clause(self):
        assert format_qm_for_tts("bullish", None) == "Bullish Quasimodo."


class TestQmPush:
    def test_title_and_body(self):
        title, body = format_qm_for_push("MNQ", "short", "60", 24110.0, 24150.0)
        assert title == "Quasimodo 1H — MNQ"
        assert body == "Bearish Quasimodo, one hour. Level 24150.00."

    def test_body_without_level(self):
        _, body = format_qm_for_push("MNQ", "long", "5", 24120.0, None)
        assert body == "Bullish Quasimodo, five minute."

    def test_title_without_tf(self):
        title, _ = format_qm_for_push("MNQ", "long", None, 24120.0, None)
        assert title == "Quasimodo — MNQ"
