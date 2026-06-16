"""
Unit tests for the WYCKSWP (Wyckoff spring/upthrust) companion alert.

WYCKSWP is a COMPANION notification source: it is parsed, stored, and announced
(TTS + push) but is DELIBERATELY NOT in TRADE_ALERT_SOURCES, so it must never
publish TradeAlertStoredEvent / reach the qualifier. These tests pin the parse
shape + the routing-constant invariants that keep it off the trade path.
"""

from constants.alert_sources import TRADE_ALERT_SOURCES, TTS_ONLY_DISPLAY_SOURCES
from services.alerts._parser import is_context_alert, parse_trade_alert

_SPRING_5M = (
    "WYCKSWP|2606161205|MNQ1!|long|Spring reclaim|24100|24130|24080|24120|"
    '{"level":24090.0,"penetration_pts":10.0,"reclaim_pts":30.0,"vol_ratio":1.4,'
    '"atr":12.0,"range_width":50.0,"subtype":"spring","confirm_mode":"recovery_close",'
    '"terminal":false,"gated":false,"tf":"5"}'
)
_TERMINAL_UPTHRUST_1H = (
    "WYCKSWP|2606161205|MNQ1!|short|Terminal upthrust 1H|24100|24180|24090|24110|"
    '{"level":24150.0,"penetration_pts":30.0,"vol_ratio":2.0,"subtype":"terminal",'
    '"confirm_mode":"recovery_close","terminal":true,"gated":false,"tf":"60"}'
)


class TestWyckswpRoutingConstants:
    def test_not_a_trade_alert_source(self):
        """The hard constraint: WYCKSWP must never enter the qualifier/trade path."""
        assert "WYCKSWP" not in TRADE_ALERT_SOURCES

    def test_is_a_display_companion_source(self):
        assert "WYCKSWP" in TTS_ONLY_DISPLAY_SOURCES

    def test_not_a_context_alert(self):
        """Routed to the trade stream (companion), not the context/level stream."""
        assert is_context_alert(_SPRING_5M) is False


class TestWyckswpParse:
    def test_spring_long_maps_to_bullish(self):
        r = parse_trade_alert(_SPRING_5M)
        assert r["source"] == "WYCKSWP"
        assert r["ticker"] == "MNQ"
        # DIR is long/short on the wire; stored bullish/bearish for the page tint.
        assert r["direction"] == "bullish"
        assert r["price"] == 24120.0  # alert-bar close
        assert r["alert_tvid"] == "2606161205"

    def test_metadata_carries_tf_subtype_level_label(self):
        meta = parse_trade_alert(_SPRING_5M)["metadata"]
        assert meta["tf"] == "5"
        assert meta["subtype"] == "spring"
        assert meta["side"] == "long"
        assert meta["label"] == "Spring reclaim"
        assert meta["level"] == 24090.0
        assert meta["tvid"] == "2606161205"
        assert meta["alert_candle_close"] == 24120.0

    def test_upthrust_short_maps_to_bearish_with_terminal_flag(self):
        r = parse_trade_alert(_TERMINAL_UPTHRUST_1H)
        assert r["direction"] == "bearish"
        meta = r["metadata"]
        assert meta["tf"] == "60"
        assert meta["subtype"] == "terminal"
        assert meta["side"] == "short"
        assert meta["terminal"] is True

    def test_missing_trailing_json_does_not_crash(self):
        """Pre-tf payloads (no trailing JSON) still parse — tf/subtype empty."""
        msg = "WYCKSWP|2606161205|MNQ1!|long|Spring reclaim|24100|24130|24080|24120"
        r = parse_trade_alert(msg)
        assert r["source"] == "WYCKSWP"
        assert r["direction"] == "bullish"
        assert r["price"] == 24120.0
        assert r["metadata"]["tf"] == ""
        assert r["metadata"]["subtype"] == ""
