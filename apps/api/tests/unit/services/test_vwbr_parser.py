"""
Unit tests for the VWAP-band reversal notification source VWBR (rolling-vwap.pine VWBR
cockpit).

VWBR is an ADVISORY notification source with the SAME contract as IBFX: parsed and
announced (TTS/push on its own trade_alerts.vwbr event) but DELIBERATELY NOT in
TRADE_ALERT_SOURCES and NEVER stored, so it must never publish TradeAlertStoredEvent /
reach the qualifier. The full spoken phrase rides in metadata.label; PRICE is the fade
target. The payload carries a 10-digit yyMMddHHmm tvid that _detect_tvid strips, leaving
TICKER|DIR|LABEL|PRICE. These pin the parse shape, the routing invariants that keep it
off the trade + context paths, and the event mapping/default.
"""

from constants.alert_sources import (
    FORECAST_ADVISORY_SOURCES,
    TRADE_ALERT_SOURCES,
    VWAP_REVERSAL_SOURCES,
)
from schemas.notifications import EVENT_DEFAULTS, event_for_source
from services.alerts._parser import is_context_alert, parse_trade_alert

# VWBR|tvid(yyMMddHHmm)|TICKER|DIR|LABEL|PRICE  (tvid stripped by _detect_tvid).
_FADE_SHORT = (
    "VWBR|2607081105|MES1!|short|"
    "upper VWAP band reclaimed, 8 EMA crossed down, fade short, target 7518, then 7495|7518.0"
)
_FADE_LONG = (
    "VWBR|2607081108|MNQ1!|long|"
    "lower VWAP band reclaimed, 8 EMA crossed up, fade long, target 22940, then 23050|22940.0"
)
_CONTINUATION = (
    "VWBR|2607081130|MES1!|up|"
    "upper VWAP band break holding past the hour, trend up, not a fade|7524.0"
)


class TestVwbrRoutingConstants:
    def test_not_trade_alert_sources(self):
        """The hard constraint: VWBR must never enter the qualifier/trade path."""
        assert "VWBR" not in TRADE_ALERT_SOURCES

    def test_is_advisory_source(self):
        assert "VWBR" in VWAP_REVERSAL_SOURCES
        assert "VWBR" in FORECAST_ADVISORY_SOURCES

    def test_not_context_alerts(self):
        """Routed to the trade stream's handler branch, not the context/level stream."""
        assert is_context_alert(_FADE_SHORT) is False
        assert is_context_alert(_CONTINUATION) is False

    def test_event_map_and_default(self):
        assert event_for_source("VWBR") == "trade_alerts.vwbr"
        ev = EVENT_DEFAULTS["trade_alerts.vwbr"]
        assert ev.tts is True
        assert ev.push is False


class TestVwbrParse:
    def test_fade_short_target_and_label(self):
        r = parse_trade_alert(_FADE_SHORT)
        assert r["source"] == "VWBR"
        assert r["ticker"] == "MES"  # MES1! normalized, tvid consumed
        assert r["direction"] == "short"
        assert r["price"] == 7518.0  # the fade target, not an entry
        assert r["metadata"]["label"].startswith("upper VWAP band reclaimed")

    def test_fade_long_lower_band(self):
        r = parse_trade_alert(_FADE_LONG)
        assert r["ticker"] == "MNQ"
        assert r["direction"] == "long"
        assert r["price"] == 22940.0
        assert "fade long" in r["metadata"]["label"]

    def test_continuation_holds(self):
        r = parse_trade_alert(_CONTINUATION)
        assert r["ticker"] == "MES"
        assert r["direction"] == "up"
        assert "not a fade" in r["metadata"]["label"]
