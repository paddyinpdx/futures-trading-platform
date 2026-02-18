"""
Unit tests for SUP/RES (S/R consolidation zone) alert parsing.

Tests cover:
- SUP format: SUP|TICKER|TOP|BOTTOM → zone_type="support"
- RES format: RES|TICKER|TOP|BOTTOM → zone_type="resistance"
- Ticker bang stripping
- Invalid/missing parts
- Routing via parse_context_alert and is_context_alert
"""

import pytest

pydantic = pytest.importorskip("pydantic", reason="pydantic required")

from services.alerts._parser import is_context_alert, parse_context_alert


class TestSUPParsing:
    """Test SUP (support zone) alert parsing."""

    def test_valid_sup_alert(self):
        result = parse_context_alert("SUP|MES1!|6880.00|6920.00")
        assert result is not None
        assert result["type"] == "zone_new"
        assert result["source"] == "SUP"
        assert result["ticker"] == "MES1"
        assert result["zone_type"] == "support"
        assert result["top_price"] == pytest.approx(6880.0)
        assert result["bottom_price"] == pytest.approx(6920.0)

    def test_sup_ticker_without_bang(self):
        result = parse_context_alert("SUP|MES1|6800.00|6830.00")
        assert result is not None
        assert result["ticker"] == "MES1"

    def test_sup_ticker_with_bang_stripped(self):
        result = parse_context_alert("SUP|MES1!|6800.00|6830.00")
        assert result is not None
        assert result["ticker"] == "MES1"

    def test_sup_fractional_prices(self):
        result = parse_context_alert("SUP|MES1!|6880.25|6920.75")
        assert result is not None
        assert result["top_price"] == pytest.approx(6880.25)
        assert result["bottom_price"] == pytest.approx(6920.75)


class TestRESParsing:
    """Test RES (resistance zone) alert parsing."""

    def test_valid_res_alert(self):
        result = parse_context_alert("RES|MES1!|6950.00|6975.00")
        assert result is not None
        assert result["type"] == "zone_new"
        assert result["source"] == "RES"
        assert result["ticker"] == "MES1"
        assert result["zone_type"] == "resistance"
        assert result["top_price"] == pytest.approx(6950.0)
        assert result["bottom_price"] == pytest.approx(6975.0)

    def test_res_ticker_with_bang_stripped(self):
        result = parse_context_alert("RES|SPX!|6100.00|6120.00")
        assert result is not None
        assert result["ticker"] == "SPX"


class TestSRZoneEdgeCases:
    """Test edge cases and error handling for SUP/RES parsing."""

    def test_missing_bottom_price_returns_none(self):
        result = parse_context_alert("SUP|MES1!|6880.00")
        assert result is None

    def test_missing_all_prices_returns_none(self):
        result = parse_context_alert("RES|MES1!")
        assert result is None

    def test_invalid_top_price_returns_none(self):
        result = parse_context_alert("SUP|MES1!|notanumber|6920.00")
        assert result is None

    def test_invalid_bottom_price_returns_none(self):
        result = parse_context_alert("RES|MES1!|6950.00|notanumber")
        assert result is None

    def test_empty_message_returns_none(self):
        result = parse_context_alert("")
        assert result is None


class TestSRZoneRouting:
    """Test that SUP/RES messages are correctly identified as context alerts."""

    def test_sup_is_context_alert(self):
        assert is_context_alert("SUP|MES1!|6880.00|6920.00") is True

    def test_res_is_context_alert(self):
        assert is_context_alert("RES|MES1!|6950.00|6975.00") is True

    def test_sup_not_misrouted_as_trade(self):
        """SUP must be context, never trade — is_context_alert must return True."""
        assert is_context_alert("SUP|MES1!|6880.00|6920.00") is True

    def test_res_not_misrouted_as_trade(self):
        """RES must be context, never trade — is_context_alert must return True."""
        assert is_context_alert("RES|MES1!|6950.00|6975.00") is True
