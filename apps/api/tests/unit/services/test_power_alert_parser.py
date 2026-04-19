"""
Unit tests for PWR/VREV/RCLM alert parsing (power-move.pine payload).

Format (pipe-delimited, 13 fields):
    SRC|TVID|TICKER|DIR|RM|BM|TR|DISP|O|H|L|C|VREV_GAP

SRC ∈ {PWR, VREV, RCLM}. PWR is the primary trade-alert entry path;
VREV/RCLM fire alerts for TTS but default to qualification.alert_types.
{vrev,rclm}.enabled = False (not opened as trades).
"""

import pytest

pydantic = pytest.importorskip("pydantic", reason="pydantic required")

from services.alerts._parser import parse_trade_alert
from subscribers.alert_subscriber import _power_candle_passes_body_gate


class TestPwrPayload:
    """13-field PWR payload with TVID."""

    def test_bullish_pwr(self):
        msg = "PWR|123456|MES1!|bullish|2.45|2.87|0.15|y|6950.00|6965.00|6945.00|6962.50|0"
        result = parse_trade_alert(msg)
        assert result["source"] == "PWR"
        # `normalize_ticker` strips the `1!` continuous-contract suffix
        assert result["ticker"] == "MES"
        assert result["direction"] == "bullish"
        assert result["price"] == pytest.approx(6962.50)
        assert result["alert_tvid"] == "123456"
        meta = result.get("metadata") or {}
        assert meta["range_multiple"] == pytest.approx(2.45)
        assert meta["body_multiple"] == pytest.approx(2.87)
        assert meta["tail_ratio"] == pytest.approx(0.15)
        assert meta["displacement"] is True
        assert meta["vrev_gap"] == 0
        assert meta["alert_candle_open"] == pytest.approx(6950.00)
        assert meta["alert_candle_high"] == pytest.approx(6965.00)
        assert meta["alert_candle_low"] == pytest.approx(6945.00)
        assert meta["alert_candle_close"] == pytest.approx(6962.50)
        assert meta["tvid"] == "123456"

    def test_bearish_pwr_no_displacement(self):
        msg = "PWR|234567|MNQ1!|bearish|1.80|2.10|0.25|n|25450.00|25452.00|25400.00|25405.00|0"
        result = parse_trade_alert(msg)
        assert result["source"] == "PWR"
        assert result["direction"] == "bearish"
        assert result["price"] == pytest.approx(25405.00)
        meta = result.get("metadata") or {}
        assert meta["displacement"] is False


class TestVrevPayload:
    """VREV alerts carry vrev_gap metadata (0 = back-to-back, 1 = sandwich)."""

    def test_vrev_back_to_back(self):
        msg = "VREV|111111|MNQ1!|bullish|1.50|2.00|0.10|n|25400.00|25420.00|25390.00|25418.00|0"
        result = parse_trade_alert(msg)
        assert result["source"] == "VREV"
        meta = result.get("metadata") or {}
        assert meta["vrev_gap"] == 0

    def test_vrev_sandwich(self):
        msg = "VREV|222222|MES1!|bearish|1.40|1.80|0.12|n|6050.00|6055.00|6020.00|6025.00|1"
        result = parse_trade_alert(msg)
        assert result["source"] == "VREV"
        meta = result.get("metadata") or {}
        assert meta["vrev_gap"] == 1


class TestRclmPayload:
    """RCLM alerts parse identically to PWR/VREV."""

    def test_rclm_bull(self):
        msg = "RCLM|333333|MNQ1!|bullish|0.80|0.60|0.40|n|25500.00|25510.00|25490.00|25505.00|0"
        result = parse_trade_alert(msg)
        assert result["source"] == "RCLM"
        assert result["direction"] == "bullish"
        assert result["price"] == pytest.approx(25505.00)


class TestPowerBodyGate:
    """_power_candle_passes_body_gate uses OHLC at parts[8-11] and a 0.70 threshold."""

    def test_strong_body_passes(self):
        # o=100 c=120 h=121 l=99 → body 20, range 22 → 0.909
        msg = "PWR|123456|MES1!|bullish|3.0|3.0|0.05|y|100.00|121.00|99.00|120.00|0"
        assert _power_candle_passes_body_gate(msg) is True

    def test_wicky_body_fails(self):
        # o=100 c=105 h=120 l=95 → body 5, range 25 → 0.20
        msg = "PWR|123456|MES1!|bullish|3.0|3.0|0.05|y|100.00|120.00|95.00|105.00|0"
        assert _power_candle_passes_body_gate(msg) is False

    def test_borderline_body_at_threshold(self):
        # body 7, range 10 → 0.70 (exactly threshold, inclusive)
        msg = "PWR|123456|MES1!|bullish|3.0|3.0|0.05|y|100.00|110.00|100.00|107.00|0"
        assert _power_candle_passes_body_gate(msg) is True

    def test_malformed_allows_by_default(self):
        # Short message — can't parse OHLC, gate allows
        assert _power_candle_passes_body_gate("PWR|123|MES|bullish|2.5") is True
