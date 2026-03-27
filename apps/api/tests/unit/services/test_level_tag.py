"""Tests for ON session helpers used by MAC."""

from services.trading._level_tag import is_on_session


class TestIsOnSession:
    def test_on_session_evening(self):
        assert is_on_session(15, 0) is True
        assert is_on_session(18, 30) is True
        assert is_on_session(23, 59) is True

    def test_on_session_early_morning(self):
        assert is_on_session(0, 0) is True
        assert is_on_session(3, 45) is True
        assert is_on_session(6, 29) is True

    def test_not_on_session(self):
        assert is_on_session(6, 30) is False
        assert is_on_session(7, 0) is False
        assert is_on_session(12, 0) is False
        assert is_on_session(13, 0) is False
        assert is_on_session(14, 59) is False
