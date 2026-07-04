"""
Unit tests for the HREV ("h"-pattern reversal) companion alert.

HREV is a COMPANION notification source from pivot-tracker.pine: parsed, stored,
and announced (TTS + push) but DELIBERATELY NOT in TRADE_ALERT_SOURCES, so it must
never publish TradeAlertStoredEvent / reach the qualifier. The source token IS the
pattern; the payload LABEL distinguishes the "possible" heads-up from the confirm.
These tests pin the parse shape + the routing-constant invariants that keep it off
the trade path.
"""

from constants.alert_sources import TRADE_ALERT_SOURCES, TTS_ONLY_DISPLAY_SOURCES
from services.alerts._parser import is_context_alert, parse_trade_alert

# HREV|TVID|TICKER|DIR|LABEL|PRICE|TF[|P1]
_HREV_POSSIBLE_BULL = "HREV|2607031234|MNQ1!|bullish|possible H pattern forming|20345.25|5|P1"
_HREV_CONFIRM_BULL = "HREV|2607031234|MNQ1!|bullish|H pattern confirmed|20360|5|P1"
_HREV_CONFIRM_BEAR = "HREV|2607031234|MNQ1!|bearish|inverted H pattern confirmed|20100|5|P1"
_HREV_NO_PUSH = "HREV|2607031234|MNQ1!|bullish|H pattern confirmed|20360|5"


class TestHrevRoutingConstants:
    def test_not_a_trade_alert_source(self):
        """The hard constraint: HREV must never enter the qualifier/trade path."""
        assert "HREV" not in TRADE_ALERT_SOURCES

    def test_is_a_display_companion_source(self):
        assert "HREV" in TTS_ONLY_DISPLAY_SOURCES

    def test_not_a_context_alert(self):
        """Routed to the trade stream (companion), not the context/level stream."""
        assert is_context_alert(_HREV_POSSIBLE_BULL) is False


class TestHrevParse:
    def test_possible_bull_maps_to_bullish(self):
        r = parse_trade_alert(_HREV_POSSIBLE_BULL)
        assert r["source"] == "HREV"
        assert r["ticker"] == "MNQ"
        assert r["direction"] == "bullish"
        assert r["price"] == 20345.25
        assert r["alert_tvid"] == "2607031234"

    def test_metadata_carries_label_tf_push_tvid(self):
        meta = parse_trade_alert(_HREV_POSSIBLE_BULL)["metadata"]
        assert meta["label"] == "possible H pattern forming"
        assert meta["tf"] == "5"
        assert meta["push"] is True
        assert meta["tvid"] == "2607031234"

    def test_confirm_label_distinguishes_stage(self):
        meta = parse_trade_alert(_HREV_CONFIRM_BULL)["metadata"]
        assert meta["label"] == "H pattern confirmed"

    def test_bear_maps_to_bearish(self):
        r = parse_trade_alert(_HREV_CONFIRM_BEAR)
        assert r["direction"] == "bearish"
        assert r["metadata"]["label"] == "inverted H pattern confirmed"

    def test_missing_push_token_leaves_push_absent(self):
        """h_push off on the indicator → no trailing |P1 → metadata has no push flag."""
        meta = parse_trade_alert(_HREV_NO_PUSH)["metadata"]
        assert "push" not in meta
        assert meta["tf"] == "5"
