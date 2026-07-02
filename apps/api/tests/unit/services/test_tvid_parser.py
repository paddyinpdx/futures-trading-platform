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

    def test_ten_digit_zone_tvid_detected(self):
        """yyMMddHHmm zone TVID (PBUtilsLib date-time scheme)."""
        parts = ["FVGNEW", "2606050700", "MNQ1!", "supply", "30042.25", "29942"]
        tvid, remaining = _detect_tvid(parts)
        assert tvid == "2606050700"
        assert remaining[0] == "MNQ1!"

    def test_ten_digit_alert_tvid_detected(self):
        """yyMMddHHmm alert TVID (current PBUtilsLib v55+ scheme — same width as zone)."""
        parts = ["FVGREV", "2606050810", "MNQ1!", "bearish", "29805.25"]
        tvid, remaining = _detect_tvid(parts)
        assert tvid == "2606050810"
        assert remaining[0] == "MNQ1!"

    def test_twelve_digit_tvid_still_tolerated(self):
        """yyMMddHHmmss — transitional v54 alert format, still accepted on parse."""
        parts = ["FVGREV", "260605080500", "MNQ1!", "bearish", "29805.25"]
        tvid, remaining = _detect_tvid(parts)
        assert tvid == "260605080500"
        assert remaining[0] == "MNQ1!"

    def test_eleven_digit_not_tvid(self):
        """Only 6/10/12 are valid widths — 11 is rejected."""
        parts = ["REV", "12345678901", "MES", "bullish"]
        tvid, remaining = _detect_tvid(parts)
        assert tvid == "000000"
        assert remaining[0] == "12345678901"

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

    def test_rvw_batched(self):
        result = parse_context_alert("RVW|MES!|rvw_d:6045.25|rvw_d_u1:6060.25")
        assert result is not None
        assert result["type"] == "levels"
        assert result["source"] == "RVW"
        assert result["levels"]["rvw_d"]["price"] == 6045.25
        assert result["levels"]["rvw_d_u1"]["price"] == 6060.25
        # −1σ band mirrored across the centerline: 2·6045.25 − 6060.25 = 6030.25
        assert result["levels"]["rvw_d_l1"]["price"] == 6030.25

    def test_rvw_alt_daily_anchor_mirrored(self):
        # The 15:00-anchored daily (rvw_dalt) is emitted alongside rvw_d for the
        # confluence detector's 21:00→15:00 swap; its −1σ mirrors like every anchor.
        result = parse_context_alert(
            "RVW|MES!|rvw_d:6045.25|rvw_d_u1:6060.25|rvw_dalt:6040.0|rvw_dalt_u1:6052.0"
        )
        assert result is not None
        assert result["levels"]["rvw_dalt"]["price"] == 6040.0
        assert result["levels"]["rvw_dalt"]["display_name"] == "Daily VWAP (15:00)"
        assert result["levels"]["rvw_dalt_u1"]["price"] == 6052.0
        # 2·6040.0 − 6052.0 = 6028.0
        assert result["levels"]["rvw_dalt_l1"]["price"] == 6028.0

    def test_kdl_legacy(self):
        result = parse_context_alert("KDL|MES!|settlement:6050|prior_close:6045")
        assert result is not None
        assert result["type"] == "levels"
        assert "settlement" in result["levels"]

    def test_vpl_json(self):
        msg = (
            'VPL|MNQ1!|{"composite":{"poc":21050.0,"vah":21120.0,"val":20980.0,'
            '"sessions":14,"basis":"globex","hvn":[21075.0],"lvn":[20940.0]},'
            '"session":{"poc":21060.0,"vah":21100.0,"val":21010.0,"hvn":[],"lvn":[]},'
            '"prior":{"poc":21040.0,"vah":21110.0,"val":20970.0}}'
        )
        result = parse_context_alert(msg)
        assert result is not None
        assert result["type"] == "levels"
        assert result["source"] == "VPL"
        lv = result["levels"]
        assert lv["c_poc"]["price"] == 21050.0
        assert lv["c_vah"]["price"] == 21120.0
        assert lv["s_poc"]["price"] == 21060.0
        assert lv["s_val"]["price"] == 21010.0
        # prior-RTH profile fans into p_* rows
        assert lv["p_poc"]["price"] == 21040.0
        assert lv["p_val"]["price"] == 20970.0
        assert "Prior POC" in lv["p_poc"]["display_name"]
        # composite HVN/LVN nodes fan into c_hvn1 / c_lvn1 (nearest-first)
        assert lv["c_hvn1"]["price"] == 21075.0
        assert lv["c_lvn1"]["price"] == 20940.0
        assert "HVN 1" in lv["c_hvn1"]["display_name"]
        # composite display name carries session count + basis for the CONF body
        assert "14 sess" in lv["c_poc"]["display_name"]
        assert "globex" in lv["c_poc"]["display_name"]

    def test_vpl_batched_fallback(self):
        result = parse_context_alert("VPL|MES!|poc:6045|vah:6060|val:6030")
        assert result is not None
        assert result["type"] == "levels"
        assert result["source"] == "VPL"
        assert result["levels"]["poc"]["price"] == 6045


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

    def test_fvgrev_legacy(self):
        msg = (
            "FVGREV|SPX|bullish|6911.5|Demand zone reversal|6905|09:45|654321|1H|final|5|"
            '{"zone_low":6875.0,"zone_high":6900.0}'
        )
        result = parse_trade_alert(msg)
        assert result["source"] == "FVGREV"
        assert result["ticker"] == "SPX"
        assert result["direction"] == "bullish"
        assert result["price"] == pytest.approx(6911.5)
        assert result["metadata"]["confirm_time"] == "09:45"
        assert result["metadata"].get("tvid") is None
        # Zone bounds now arrive via the trailing JSON.
        assert result["metadata"]["zone_low"] == 6875.0
        assert result["metadata"]["zone_high"] == 6900.0


# =============================================================================
# Trade alerts: WITH TVID
# =============================================================================


class TestTradeAlertWithTvid:
    """Trade alerts with TVID (field 2) must parse correctly."""

    def test_fvgrev_with_tvid(self):
        msg = (
            "FVGREV|192837|SPX|bullish|6911.5|Demand zone reversal|6905|09:45|654321|1H|final|5|"
            '{"zone_low":6875.0,"zone_high":6900.0}'
        )
        result = parse_trade_alert(msg)
        assert result["source"] == "FVGREV"
        assert result["ticker"] == "SPX"
        assert result["direction"] == "bullish"
        assert result["price"] == pytest.approx(6911.5)
        assert result["metadata"]["confirm_time"] == "09:45"
        assert result["metadata"]["tvid"] == "192837"
        # Zone bounds now arrive via the trailing JSON.
        assert result["metadata"]["zone_low"] == 6875.0
        assert result["metadata"]["zone_high"] == 6900.0
        # FVGREV EXTREME field (formerly stored as fvgrev_invalid_price) is no
        # longer kept — the pending-LMT invalidation feature was removed 2026-05-12.
        assert "fvgrev_invalid_price" not in result["metadata"]


# =============================================================================
# is_context_alert routing with TVID
# =============================================================================


class TestRoutingWithTvid:
    """TVID must not affect alert type routing."""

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
        msg = "FVGREV|192837|SPX|bullish|6911.5|Demand zone reversal|6905|09:45|654321|1H|final|5"
        result = parse_trade_alert(msg)
        assert result["zone_tvid"] == "654321"

    def test_fvgrev_no_zone_tvid_when_field_not_six_digits(self):
        """A non-TVID in the zone_tvid slot → no zone_tvid."""
        msg = "FVGREV|192837|SPX|bullish|6911.5|Demand zone reversal|6905|09:45|notanid|1H|final|5"
        result = parse_trade_alert(msg)
        assert result.get("zone_tvid") is None

    def test_fvgrev_legacy_no_tvid_no_zone_tvid(self):
        """FVGREV without any TVID (alert or zone)."""
        msg = "FVGREV|SPX|bullish|6911.5|Demand zone reversal|6905|09:45|notanid|1H|final|5"
        result = parse_trade_alert(msg)
        assert result.get("alert_tvid") is None
        assert result.get("zone_tvid") is None

    def test_rev_has_no_zone_tvid(self):
        """Only FVGREV gets zone_tvid, not REV."""
        msg = "REV|384729|MES1!|bullish|Engulfment|78|6950.25|6965.50|6948.00|6963.25"
        result = parse_trade_alert(msg)
        assert result.get("zone_tvid") is None
