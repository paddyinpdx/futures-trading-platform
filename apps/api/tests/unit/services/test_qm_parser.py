"""
Unit tests for the QM (quasimodo) companion alert.

QM is a COMPANION notification source: it is parsed, stored, and announced
(TTS + push) but is DELIBERATELY NOT in TRADE_ALERT_SOURCES, so it must never
publish TradeAlertStoredEvent / reach the qualifier. These tests pin the parse
shape + the routing-constant invariants that keep it off the trade path.
"""

from constants.alert_sources import TRADE_ALERT_SOURCES, TTS_ONLY_DISPLAY_SOURCES
from services.alerts._parser import is_context_alert, parse_trade_alert

_QM_LONG_5M = (
    "QM|2606142105|MNQ1!|long|QM long · break|24100|24130|24080|24120|"
    '{"level":24090.0,"head":24050.0,"base":24160.0,"head_ext_pts":40.0,'
    '"trigger":"break","entry_mode":"either","subtype":"qm","retrace_bars":3,'
    '"tf":"5","gated":false}'
)
_QM_SHORT_DEEP_1H = (
    "QM|2606142105|MNQ1!|short|QM short (deep) · break|24180|24200|24100|24110|"
    '{"level":24190.0,"trigger":"break","subtype":"deep","entry_mode":"either",'
    '"tf":"60","gated":false}'
)


class TestQmRoutingConstants:
    def test_not_a_trade_alert_source(self):
        """The hard constraint: QM must never enter the qualifier/trade path."""
        assert "QM" not in TRADE_ALERT_SOURCES

    def test_is_a_display_companion_source(self):
        assert "QM" in TTS_ONLY_DISPLAY_SOURCES

    def test_not_a_context_alert(self):
        """Routed to the trade stream (companion), not the context/level stream."""
        assert is_context_alert(_QM_LONG_5M) is False


class TestQmParse:
    def test_long_maps_to_bullish(self):
        r = parse_trade_alert(_QM_LONG_5M)
        assert r["source"] == "QM"
        assert r["ticker"] == "MNQ"
        # DIR is long/short on the wire; stored bullish/bearish for the page tint.
        assert r["direction"] == "bullish"
        assert r["price"] == 24120.0  # alert-bar close
        assert r["alert_tvid"] == "2606142105"

    def test_metadata_carries_tf_subtype_trigger_level_label(self):
        meta = parse_trade_alert(_QM_LONG_5M)["metadata"]
        assert meta["tf"] == "5"
        assert meta["subtype"] == "qm"
        assert meta["trigger"] == "break"
        assert meta["side"] == "long"
        assert meta["label"] == "QM long · break"
        assert meta["level"] == 24090.0
        assert meta["tvid"] == "2606142105"
        assert meta["alert_candle_close"] == 24120.0

    def test_short_deep_maps_to_bearish(self):
        r = parse_trade_alert(_QM_SHORT_DEEP_1H)
        assert r["direction"] == "bearish"
        meta = r["metadata"]
        assert meta["tf"] == "60"
        assert meta["subtype"] == "deep"
        assert meta["side"] == "short"
        assert meta["trigger"] == "break"

    def test_missing_trailing_json_does_not_crash(self):
        """Pre-tf payloads (no trailing JSON) still parse — tf/subtype/trigger empty."""
        msg = "QM|2606142105|MNQ1!|long|QM long · break|24100|24130|24080|24120"
        r = parse_trade_alert(msg)
        assert r["source"] == "QM"
        assert r["direction"] == "bullish"
        assert r["price"] == 24120.0
        assert r["metadata"]["tf"] == ""
        assert r["metadata"]["subtype"] == ""
        assert r["metadata"]["trigger"] == ""
