"""
Unit tests for REV/REVM alert parsing with new intra-bar format.

Tests cover:
- 5-part (old format): REV|TICKER|DIR|PATTERN|PRICE
- 7-part (new format): REV|TICKER|DIR|PATTERN|PRICE|STOP|CONFIRM_TIME
- 8-part (with confidence): same as 7-part plus trailing confidence score
- REVM variant: same parsing as REV
"""

import pytest

pydantic = pytest.importorskip("pydantic", reason="pydantic required")

from services.alerts._parser import parse_trade_alert


class TestRevOldFormat:
    """Test 5-part (legacy) REV format: REV|TICKER|DIR|PATTERN|PRICE."""

    def test_bullish_rev_5_part(self):
        result = parse_trade_alert("REV|MES|bullish|Pinbar|6050.00")
        assert result["source"] == "REV"
        assert result["ticker"] == "MES"
        assert result["direction"] == "bullish"
        assert result["pattern_type"] == "Pinbar"
        assert result["price"] == pytest.approx(6050.0)
        assert result.get("metadata") is None

    def test_bearish_rev_5_part(self):
        result = parse_trade_alert("REV|MES|bearish|Engulfing|6080.25")
        assert result["source"] == "REV"
        assert result["ticker"] == "MES"
        assert result["direction"] == "bearish"
        assert result["pattern_type"] == "Engulfing"
        assert result["price"] == pytest.approx(6080.25)
        assert result.get("metadata") is None

    def test_ticker_with_bang(self):
        """Trailing ! on ticker should be stripped."""
        result = parse_trade_alert("REV|MES!|bullish|Pinbar|6050.00")
        assert result["ticker"] == "MES"


class TestRevNewFormat:
    """Test 7-part (new) REV format: REV|TICKER|DIR|PATTERN|PRICE|STOP|CONFIRM_TIME."""

    def test_bullish_rev_7_part(self):
        result = parse_trade_alert("REV|MES|bullish|Pinbar|6050.00|6045.50|2026-02-10T09:15:00")
        assert result["source"] == "REV"
        assert result["ticker"] == "MES"
        assert result["direction"] == "bullish"
        assert result["pattern_type"] == "Pinbar"
        assert result["price"] == pytest.approx(6050.0)
        assert result["metadata"] is not None
        assert result["metadata"]["cancel_pending_price"] == pytest.approx(6045.5)
        assert result["metadata"]["confirm_time"] == "2026-02-10T09:15:00"

    def test_bearish_rev_7_part(self):
        result = parse_trade_alert("REV|MES|bearish|Engulfing|6080.25|6085.75|2026-02-10T10:30:00")
        assert result["source"] == "REV"
        assert result["direction"] == "bearish"
        assert result["price"] == pytest.approx(6080.25)
        assert result["metadata"]["cancel_pending_price"] == pytest.approx(6085.75)
        assert result["metadata"]["confirm_time"] == "2026-02-10T10:30:00"


class TestRevWithConfidence:
    """Test 8-part REV format: same as 7-part plus confidence score.

    Confidence (parts[7]) is stored only in the raw tv_alert_message.
    Metadata should contain cancel_pending_price and confirm_time, same as 7-part.
    """

    def test_8_part_with_confidence(self):
        result = parse_trade_alert("REV|MES|bullish|Pinbar|6050.00|6045.50|2026-02-10T09:15:00|82")
        assert result["source"] == "REV"
        assert result["ticker"] == "MES"
        assert result["direction"] == "bullish"
        assert result["price"] == pytest.approx(6050.0)
        # Metadata should still be the same as 7-part
        assert result["metadata"] is not None
        assert result["metadata"]["cancel_pending_price"] == pytest.approx(6045.5)
        assert result["metadata"]["confirm_time"] == "2026-02-10T09:15:00"

    def test_confidence_not_in_metadata(self):
        """Confidence is NOT in metadata — only in raw message for analysis."""
        result = parse_trade_alert("REV|MES|bullish|Pinbar|6050.00|6045.50|2026-02-10T09:15:00|82")
        assert "confidence" not in result.get("metadata", {})


class TestRevmVariant:
    """REVM (manual reversal) uses same parsing as REV."""

    def test_revm_5_part(self):
        result = parse_trade_alert("REVM|MES|bullish|Manual|6050.00")
        assert result["source"] == "REVM"
        assert result["ticker"] == "MES"
        assert result["direction"] == "bullish"
        assert result["price"] == pytest.approx(6050.0)
        assert result.get("metadata") is None

    def test_revm_7_part(self):
        result = parse_trade_alert("REVM|MES|bearish|Manual|6080.00|6085.50|2026-02-10T11:00:00")
        assert result["source"] == "REVM"
        assert result["metadata"] is not None
        assert result["metadata"]["cancel_pending_price"] == pytest.approx(6085.5)
        assert result["metadata"]["confirm_time"] == "2026-02-10T11:00:00"

    def test_revm_8_part(self):
        result = parse_trade_alert("REVM|MES|bullish|Manual|6050.00|6045.50|2026-02-10T09:15:00|75")
        assert result["source"] == "REVM"
        assert result["metadata"]["cancel_pending_price"] == pytest.approx(6045.5)


class TestHLSFormat:
    """Test HLS format: HLS|TICKER|DIRECTION|LEVEL_NAME touch at PRICE."""

    def test_bearish_hls_prior_rth_high(self):
        result = parse_trade_alert("HLS|MES|bearish|Prior RTH High touch at 6050.25")
        assert result["source"] == "HLS"
        assert result["ticker"] == "MES"
        assert result["direction"] == "bearish"
        assert result["pattern_type"] == "Prior RTH High"
        assert result["price"] == pytest.approx(6050.25)

    def test_bullish_hls_prior_rth_low(self):
        result = parse_trade_alert("HLS|MES|bullish|Prior RTH Low touch at 5980.00")
        assert result["source"] == "HLS"
        assert result["ticker"] == "MES"
        assert result["direction"] == "bullish"
        assert result["pattern_type"] == "Prior RTH Low"
        assert result["price"] == pytest.approx(5980.0)

    def test_hls_overnight_high(self):
        result = parse_trade_alert("HLS|MES|bearish|Overnight High touch at 6100.50")
        assert result["source"] == "HLS"
        assert result["ticker"] == "MES"
        assert result["direction"] == "bearish"
        assert result["pattern_type"] == "Overnight High"
        assert result["price"] == pytest.approx(6100.5)

    def test_hls_settlement(self):
        result = parse_trade_alert("HLS|MES|bullish|Settlement touch at 5950.75")
        assert result["source"] == "HLS"
        assert result["ticker"] == "MES"
        assert result["direction"] == "bullish"
        assert result["pattern_type"] == "Settlement"
        assert result["price"] == pytest.approx(5950.75)

    def test_hls_ticker_with_bang(self):
        """Trailing ! on ticker should be stripped."""
        result = parse_trade_alert("HLS|MES!|bearish|Prior RTH High touch at 6050.25")
        assert result["ticker"] == "MES"

    def test_hls_no_metadata(self):
        """HLS alerts should not have metadata."""
        result = parse_trade_alert("HLS|MES|bearish|Prior RTH High touch at 6050.25")
        assert result.get("metadata") is None

    def test_hls_too_few_parts(self):
        """HLS with < 4 parts falls through to generic parsing."""
        result = parse_trade_alert("HLS|MES|bearish")
        assert result["source"] == "HLS"
        # Falls through to generic direction extraction
        assert result["direction"] == "bearish"
        # Price and pattern_type come from fallback parsing
        assert result["pattern_type"] is None or result["pattern_type"] != "PrevHigh"


class TestFVGMOFormat:
    """Test FVGMO format: FVGMO|TICKER|DIRECTION|ENTRY|ZONE_HIGH|ZONE_LOW."""

    def test_bullish_fvgmo(self):
        result = parse_trade_alert("FVGMO|MES|bullish|6050.25|6055.00|6045.00")
        assert result["source"] == "FVGMO"
        assert result["ticker"] == "MES"
        assert result["direction"] == "bullish"
        assert result["pattern_type"] == "FVG MO"
        assert result["price"] == pytest.approx(6050.25)
        assert result["metadata"]["zone_high"] == pytest.approx(6055.0)
        assert result["metadata"]["zone_low"] == pytest.approx(6045.0)

    def test_bearish_fvgmo(self):
        result = parse_trade_alert("FVGMO|MES|bearish|6045.00|6055.00|6045.00")
        assert result["source"] == "FVGMO"
        assert result["ticker"] == "MES"
        assert result["direction"] == "bearish"
        assert result["pattern_type"] == "FVG MO"
        assert result["price"] == pytest.approx(6045.0)
        assert result["metadata"]["zone_high"] == pytest.approx(6055.0)
        assert result["metadata"]["zone_low"] == pytest.approx(6045.0)

    def test_fvgmo_ticker_with_bang(self):
        """Trailing ! on ticker should be stripped."""
        result = parse_trade_alert("FVGMO|MES!|bullish|6050.25|6055.00|6045.00")
        assert result["ticker"] == "MES"

    def test_fvgmo_too_few_parts(self):
        """FVGMO with < 6 parts falls through to generic parsing."""
        result = parse_trade_alert("FVGMO|MES|bullish|6050.25")
        assert result["source"] == "FVGMO"
        # No zone metadata since we didn't have enough parts for FVGMO-specific parsing
        assert result.get("metadata") is None or "zone_high" not in result.get("metadata", {})
