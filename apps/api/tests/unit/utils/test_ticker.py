"""Unit tests for utils.ticker helpers used by the off-instrument auto-P1 path."""

import pytest

from utils.ticker import PRIMARY_TICKERS, extract_message_ticker


class TestExtractMessageTicker:
    """Leading-token ticker extraction from plain-text (sourceless) alerts."""

    @pytest.mark.parametrize(
        "message,expected",
        [
            ("MNQ1! Adaptive RSI: bearish divergence", "MNQ"),
            ("MES1! tagged VWAP", "MES"),
            ("SPX above 6500", "SPX"),
            ("NVDA broke 500", "NVDA"),
            ("ES bounced off VAL", "ES"),
        ],
    )
    def test_leading_ticker_extracted(self, message, expected):
        assert extract_message_ticker(message) == expected

    @pytest.mark.parametrize(
        "message",
        [
            "Reversal at 6050",  # leading word is not an all-caps token
            "Pending FVGREV reversal at 6050",  # FVGREV is mid-message, not leading
            "broke above the level",  # lowercase
            "",  # empty
            "P1 reversal",  # single leading uppercase letter, not a ticker
        ],
    )
    def test_no_leading_ticker_returns_empty(self, message):
        assert extract_message_ticker(message) == ""

    def test_mid_message_uppercase_not_extracted(self):
        # POC/VAL appear mid-message; only the leading token is considered.
        assert extract_message_ticker("watching POC and VAL") == ""

    def test_primary_set_contents(self):
        assert PRIMARY_TICKERS == frozenset({"MES", "MNQ", "SPX"})
