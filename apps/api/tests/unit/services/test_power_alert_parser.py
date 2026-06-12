"""
Unit tests for NWC ("noteworthy candle") alert parsing (noteworthy-candles.pine payload).

Format (pipe-delimited):
    NWC|TVID|TICKER|SUBTYPE|DIR|LABEL|O|H|L|C

Single generic heads-up source — the formation type rides in SUBTYPE (machine
code) + LABEL (spoken phrase). Informational only (TTS-only; never opens trades).
"""

import pytest

pydantic = pytest.importorskip("pydantic", reason="pydantic required")

from services.alerts._parser import parse_trade_alert


class TestNwcPayload:
    """NWC payload with TVID — subtype/label + OHLC survive the parse."""

    def test_bullish_engulfing(self):
        msg = "NWC|123456|MES1!|engulf|bullish|engulfing|6950.00|6965.00|6945.00|6962.50"
        result = parse_trade_alert(msg)
        assert result["source"] == "NWC"
        # `normalize_ticker` strips the `1!` continuous-contract suffix
        assert result["ticker"] == "MES"
        assert result["direction"] == "bullish"
        assert result["pattern_type"] == "engulf"
        assert result["price"] == pytest.approx(6962.50)
        assert result["alert_tvid"] == "123456"
        meta = result.get("metadata") or {}
        assert meta["subtype"] == "engulf"
        assert meta["label"] == "engulfing"
        assert meta["alert_candle_open"] == pytest.approx(6950.00)
        assert meta["alert_candle_high"] == pytest.approx(6965.00)
        assert meta["alert_candle_low"] == pytest.approx(6945.00)
        assert meta["alert_candle_close"] == pytest.approx(6962.50)
        assert meta["tvid"] == "123456"

    def test_bearish_power_move(self):
        msg = "NWC|234567|MNQ1!|pwr|bearish|power move|25450.00|25452.00|25400.00|25405.00"
        result = parse_trade_alert(msg)
        assert result["source"] == "NWC"
        assert result["direction"] == "bearish"
        assert result["price"] == pytest.approx(25405.00)
        meta = result.get("metadata") or {}
        assert meta["subtype"] == "pwr"
        assert meta["label"] == "power move"

    def test_multi_tf_uturn_label(self):
        """U-Turn formations carry the TF in subtype + label (no separate field)."""
        msg = "NWC|333333|MNQ1!|u15|bullish|15 minute U-Turn|25400.00|25420.00|25390.00|25418.00"
        result = parse_trade_alert(msg)
        assert result["source"] == "NWC"
        meta = result.get("metadata") or {}
        assert meta["subtype"] == "u15"
        assert meta["label"] == "15 minute U-Turn"
