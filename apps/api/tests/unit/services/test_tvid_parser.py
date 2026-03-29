"""
Unit tests for TVID (TradingView ID) detection and parsing.

Tests cover:
- _detect_tvid() helper: TVID extraction and field shifting
- Backward compatibility: legacy messages (no TVID) parse identically
- TVID propagation in parse_context_alert for zone alerts
- TVID propagation in parse_trade_alert for REV/REVM/FVGREV
- extract_tvid() utility function
"""

import pytest

pydantic = pytest.importorskip("pydantic", reason="pydantic required")

from services.alerts._parser import (
    _detect_tvid,
    is_context_alert,
    parse_context_alert,
    parse_trade_alert,
)
from utils.tvid import extract_tvid


# =============================================================================
# _detect_tvid() helper
# =============================================================================


class TestDetectTvid:
    """Test TVID detection from pipe-delimited parts."""

    def test_six_digit_tvid_detected(self):
        parts = ["SUP", "384729", "MES!", "6880.00", "6920.00"]
        tvid, remaining = _detect_tvid(parts)
        assert tvid == "384729"
        assert remaining == ["MES!", "6880.00", "6920.00"]

    def test_no_tvid_ticker_stays(self):
        parts = ["SUP", "MES!", "6880.00", "6920.00"]
        tvid, remaining = _detect_tvid(parts)
        assert tvid == "000000"
        assert remaining == ["MES!", "6880.00", "6920.00"]

    def test_ticker_not_mistaken_for_tvid(self):
        """MES1! has non-digit chars, should NOT match TVID."""
        parts = ["REV", "MES1!", "bullish", "Pinbar", "6050.00"]
        tvid, remaining = _detect_tvid(parts)
        assert tvid == "000000"
        assert remaining[0] == "MES1!"

    def test_five_digit_not_tvid(self):
        parts = ["REV", "12345", "MES", "bullish"]
        tvid, remaining = _detect_tvid(parts)
        assert tvid == "000000"
        assert remaining[0] == "12345"

    def test_seven_digit_not_tvid(self):
        parts = ["REV", "1234567", "MES", "bullish"]
        tvid, remaining = _detect_tvid(parts)
        assert tvid == "000000"
        assert remaining[0] == "1234567"

    def test_zero_padded_tvid(self):
        parts = ["SUP", "000001", "MES", "6880.00", "6920.00"]
        tvid, remaining = _detect_tvid(parts)
        assert tvid == "000001"
        assert remaining[0] == "MES"

    def test_all_zeros_tvid(self):
        """000000 is a valid 6-digit match but semantically means 'no TVID'."""
        parts = ["SUP", "000000", "MES", "6880.00", "6920.00"]
        tvid, remaining = _detect_tvid(parts)
        assert tvid == "000000"
        assert remaining[0] == "MES"

    def test_too_few_parts(self):
        parts = ["SUP"]
        tvid, remaining = _detect_tvid(parts)
        assert tvid == "000000"
        assert remaining == []


# =============================================================================
# extract_tvid() utility
# =============================================================================


class TestExtractTvid:
    """Test extract_tvid() from full alert messages."""

    def test_with_tvid(self):
        assert extract_tvid("SUP|384729|MES|6880.00|6920.00") == "384729"

    def test_without_tvid(self):
        assert extract_tvid("SUP|MES|6880.00|6920.00") == "000000"

    def test_rev_with_tvid(self):
        assert extract_tvid("REV|123456|MES|bullish|Pinbar|6050") == "123456"

    def test_empty_string(self):
        assert extract_tvid("") == "000000"

    def test_no_pipes(self):
        assert extract_tvid("just a message") == "000000"


# =============================================================================
# Context alerts: backward compatibility (no TVID)
# =============================================================================


class TestContextAlertBackwardCompat:
    """Legacy messages without TVID must parse identically to before."""

    def test_sup_legacy(self):
        result = parse_context_alert("SUP|MES!|6880.00|6920.00")
        assert result is not None
        assert result["type"] == "zone_new"
        assert result["ticker"] == "MES"
        assert result["zone_type"] == "support"
        assert result["top_price"] == pytest.approx(6880.0)
        assert result["bottom_price"] == pytest.approx(6920.0)
        assert result.get("tvid") is None

    def test_res_legacy(self):
        result = parse_context_alert("RES|MES!|6950.00|6975.00")
        assert result is not None
        assert result["zone_type"] == "resistance"
        assert result.get("tvid") is None

    def test_fvgnew_legacy(self):
        result = parse_context_alert("FVGNEW|MES!|demand|6045|6040")
        assert result is not None
        assert result["type"] == "zone_new"
        assert result["zone_type"] == "demand"
        assert result["top_price"] == pytest.approx(6045.0)
        assert result["bottom_price"] == pytest.approx(6040.0)
        assert result.get("tvid") is None

    def test_fvgfill_legacy(self):
        result = parse_context_alert("FVGFILL|MES!|demand|6050|6045")
        assert result is not None
        assert result["type"] == "zone_fill"
        assert result.get("tvid") is None

    def test_supfill_legacy(self):
        result = parse_context_alert("SUPFILL|MES!|6914.00|6889.00")
        assert result is not None
        assert result["type"] == "zone_fill"
        assert result["zone_type"] == "support"
        assert result.get("tvid") is None

    def test_resfill_legacy(self):
        result = parse_context_alert("RESFILL|MES!|6924.50|6887.25")
        assert result is not None
        assert result["type"] == "zone_fill"
        assert result["zone_type"] == "resistance"
        assert result.get("tvid") is None

    def test_ma_legacy(self):
        result = parse_context_alert("MA|MES!|5m8EMA|6048.75")
        assert result is not None
        assert result["type"] == "level"
        assert result["name"] == "5m8EMA"

    def test_rvw_legacy(self):
        result = parse_context_alert("RVW|MES!|D|6045.25")
        assert result is not None
        assert result["type"] == "level"

    def test_kdl_legacy(self):
        result = parse_context_alert("KDL|MES!|settlement:6050|prior_close:6045")
        assert result is not None
        assert result["type"] == "levels"
        assert "settlement" in result["levels"]


# =============================================================================
# Context alerts: WITH TVID
# =============================================================================


class TestContextAlertWithTvid:
    """Messages with TVID (field 2) must parse correctly with shifted indices."""

    def test_sup_with_tvid(self):
        result = parse_context_alert("SUP|384729|MES!|6880.00|6920.00")
        assert result is not None
        assert result["type"] == "zone_new"
        assert result["ticker"] == "MES"
        assert result["zone_type"] == "support"
        assert result["top_price"] == pytest.approx(6880.0)
        assert result["bottom_price"] == pytest.approx(6920.0)
        assert result["tvid"] == "384729"

    def test_res_with_tvid(self):
        result = parse_context_alert("RES|192837|MES!|6950.00|6975.00")
        assert result is not None
        assert result["zone_type"] == "resistance"
        assert result["ticker"] == "MES"
        assert result["top_price"] == pytest.approx(6950.0)
        assert result["tvid"] == "192837"

    def test_supfill_with_tvid(self):
        result = parse_context_alert("SUPFILL|456789|MES!|6914.00|6889.00")
        assert result is not None
        assert result["type"] == "zone_fill"
        assert result["ticker"] == "MES"
        assert result["zone_type"] == "support"
        assert result["top_price"] == pytest.approx(6914.0)
        assert result["bottom_price"] == pytest.approx(6889.0)
        assert result["tvid"] == "456789"

    def test_resfill_with_tvid(self):
        result = parse_context_alert("RESFILL|111222|MES!|6924.50|6887.25")
        assert result is not None
        assert result["type"] == "zone_fill"
        assert result["zone_type"] == "resistance"
        assert result["tvid"] == "111222"

    def test_fvgnew_with_tvid(self):
        result = parse_context_alert("FVGNEW|654321|MES!|demand|6045|6040")
        assert result is not None
        assert result["type"] == "zone_new"
        assert result["ticker"] == "MES"
        assert result["zone_type"] == "demand"
        assert result["top_price"] == pytest.approx(6045.0)
        assert result["bottom_price"] == pytest.approx(6040.0)
        assert result["tvid"] == "654321"

    def test_fvgfill_with_tvid(self):
        result = parse_context_alert("FVGFILL|999888|MES!|demand|6050|6045")
        assert result is not None
        assert result["type"] == "zone_fill"
        assert result["ticker"] == "MES"
        assert result["zone_type"] == "demand"
        assert result["tvid"] == "999888"

    def test_ma_with_tvid_no_tvid_stored(self):
        """MA alerts don't store TVID — just verify parsing still works."""
        result = parse_context_alert("MA|123456|MES!|5m8EMA|6048.75")
        assert result is not None
        assert result["type"] == "level"
        assert result["ticker"] == "MES"
        assert result["name"] == "5m8EMA"

    def test_kdl_with_tvid_no_tvid_stored(self):
        """KDL alerts don't store TVID — verify parsing works with shifted fields."""
        result = parse_context_alert("KDL|123456|MES!|settlement:6050")
        assert result is not None
        assert result["type"] == "levels"
        assert result["ticker"] == "MES"
        assert "settlement" in result["levels"]


# =============================================================================
# Trade alerts: backward compatibility (no TVID)
# =============================================================================


class TestTradeAlertBackwardCompat:
    """Legacy trade alert messages without TVID must parse identically."""

    def test_rev_new_format_9part_legacy(self):
        msg = "REV|MES|bullish|Engulfment|78|6950.25|6965.50|6948.00|6963.25"
        result = parse_trade_alert(msg)
        assert result["source"] == "REV"
        assert result["ticker"] == "MES"
        assert result["direction"] == "bullish"
        assert result["pattern_type"] == "Engulfment"
        assert result["price"] == pytest.approx(6963.25)
        assert result["metadata"]["confidence"] == pytest.approx(78.0)
        assert result["metadata"]["alert_candle_open"] == pytest.approx(6950.25)
        assert result["metadata"].get("tvid") is None

    def test_fvgrev_legacy(self):
        msg = "FVGREV|SPX|bullish|6911.5|Demand zone reversal|6905|6875|6900|09:45"
        result = parse_trade_alert(msg)
        assert result["source"] == "FVGREV"
        assert result["ticker"] == "SPX"
        assert result["direction"] == "bullish"
        assert result["price"] == pytest.approx(6911.5)
        assert result["metadata"]["confirm_time"] == "09:45"
        assert result["metadata"].get("tvid") is None
        assert "zone_low" not in result["metadata"]
        assert "zone_high" not in result["metadata"]


# =============================================================================
# Trade alerts: WITH TVID
# =============================================================================


class TestTradeAlertWithTvid:
    """Trade alerts with TVID (field 2) must parse correctly."""

    def test_rev_new_format_with_tvid(self):
        msg = "REV|384729|MES|bullish|Engulfment|78|6950.25|6965.50|6948.00|6963.25"
        result = parse_trade_alert(msg)
        assert result["source"] == "REV"
        assert result["ticker"] == "MES"
        assert result["direction"] == "bullish"
        assert result["pattern_type"] == "Engulfment"
        assert result["price"] == pytest.approx(6963.25)
        assert result["metadata"]["confidence"] == pytest.approx(78.0)
        assert result["metadata"]["alert_candle_open"] == pytest.approx(6950.25)
        assert result["metadata"]["alert_candle_high"] == pytest.approx(6965.50)
        assert result["metadata"]["alert_candle_low"] == pytest.approx(6948.00)
        assert result["metadata"]["alert_candle_close"] == pytest.approx(6963.25)
        assert result["metadata"]["tvid"] == "384729"

    def test_rev_new_format_with_tvid_and_confirm_time(self):
        msg = "REV|384729|MES|bullish|Engulfment|78|6950.25|6965.50|6948.00|6963.25|09:15"
        result = parse_trade_alert(msg)
        assert result["metadata"]["tvid"] == "384729"
        assert result["metadata"]["confirm_time"] == "09:15"

    def test_revm_with_tvid(self):
        msg = "REVM|111222|MES|bearish|Manual|6080.00|6085.50|2026-02-10T10:30:00"
        result = parse_trade_alert(msg)
        assert result["source"] == "REVM"
        assert result["ticker"] == "MES"
        assert result["direction"] == "bearish"
        assert result["price"] == pytest.approx(6080.0)
        assert result["metadata"]["cancel_pending_price"] == pytest.approx(6085.5)
        assert result["metadata"]["tvid"] == "111222"

    def test_rev_5part_with_tvid(self):
        msg = "REV|654321|MES|bullish|Pinbar|6050.00"
        result = parse_trade_alert(msg)
        assert result["source"] == "REV"
        assert result["ticker"] == "MES"
        assert result["direction"] == "bullish"
        assert result["pattern_type"] == "Pinbar"
        assert result["price"] == pytest.approx(6050.0)

    def test_fvgrev_with_tvid(self):
        msg = "FVGREV|192837|SPX|bullish|6911.5|Demand zone reversal|6905|6875|6900|09:45"
        result = parse_trade_alert(msg)
        assert result["source"] == "FVGREV"
        assert result["ticker"] == "SPX"
        assert result["direction"] == "bullish"
        assert result["price"] == pytest.approx(6911.5)
        assert result["metadata"]["cancel_pending_price"] == pytest.approx(6905.0)
        assert result["metadata"]["confirm_time"] == "09:45"
        assert result["metadata"]["tvid"] == "192837"
        assert "zone_low" not in result["metadata"]
        assert "zone_high" not in result["metadata"]


# =============================================================================
# is_context_alert routing with TVID
# =============================================================================


class TestRoutingWithTvid:
    """TVID must not affect alert type routing."""

    def test_rev_with_tvid_not_context(self):
        assert is_context_alert("REV|384729|MES|bullish|Pinbar|6050") is False

    def test_sup_with_tvid_is_context(self):
        assert is_context_alert("SUP|384729|MES|6880|6920") is True

    def test_fvgrev_with_tvid_not_context(self):
        assert (
            is_context_alert("FVGREV|192837|SPX|bullish|6911|reason|6905|6875|6900|09:45") is False
        )

    def test_fvgnew_with_tvid_is_context(self):
        assert is_context_alert("FVGNEW|654321|MES|demand|6045|6040") is True


# =============================================================================
# alert_tvid / zone_tvid first-class fields
# =============================================================================


class TestAlertTvidField:
    """parse_trade_alert() populates alert_tvid from TVID in parts[1]."""

    def test_rev_with_tvid(self):
        msg = "REV|384729|MES1!|bullish|Engulfment|78|6950.25|6965.50|6948.00|6963.25"
        result = parse_trade_alert(msg)
        assert result["alert_tvid"] == "384729"

    def test_rev_without_tvid(self):
        msg = "REV|MES1!|bullish|Engulfment|78|6950.25|6965.50|6948.00|6963.25"
        result = parse_trade_alert(msg)
        assert result.get("alert_tvid") is None

    def test_fvgrev_with_tvid(self):
        msg = "FVGREV|192837|SPX|bullish|6911.5|Demand zone reversal|6905|6875|6900|09:45|654321"
        result = parse_trade_alert(msg)
        assert result["alert_tvid"] == "192837"

    def test_mac_with_tvid(self):
        msg = "MAC|112233|MNQ1!|bullish|Golden Cross|25699.25"
        result = parse_trade_alert(msg)
        assert result["alert_tvid"] == "112233"


class TestZoneTvidField:
    """parse_trade_alert() populates zone_tvid for FVGREV from last pipe field."""

    def test_fvgrev_zone_tvid_extracted(self):
        msg = "FVGREV|192837|SPX|bullish|6911.5|Demand zone reversal|6905|6875|6900|09:45|654321"
        result = parse_trade_alert(msg)
        assert result["zone_tvid"] == "654321"

    def test_fvgrev_no_zone_tvid_when_last_field_not_six_digits(self):
        """Legacy FVGREV messages without zone TVID should have no zone_tvid."""
        msg = "FVGREV|192837|SPX|bullish|6911.5|Demand zone reversal|6905|6875|6900|09:45"
        result = parse_trade_alert(msg)
        assert result.get("zone_tvid") is None

    def test_fvgrev_legacy_no_tvid_no_zone_tvid(self):
        """Very old FVGREV messages without any TVID."""
        msg = "FVGREV|SPX|bullish|6911.5|Demand zone reversal|6905|6875|6900|09:45"
        result = parse_trade_alert(msg)
        assert result.get("alert_tvid") is None
        assert result.get("zone_tvid") is None

    def test_rev_has_no_zone_tvid(self):
        """Only FVGREV gets zone_tvid, not REV."""
        msg = "REV|384729|MES1!|bullish|Engulfment|78|6950.25|6965.50|6948.00|6963.25"
        result = parse_trade_alert(msg)
        assert result.get("zone_tvid") is None
