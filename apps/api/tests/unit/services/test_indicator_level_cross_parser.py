"""
Unit tests for the indicator "Level Crosses" notification sources (moving-averages.pine):
EMAX5 (5m 8/21 EMA golden/death cross) and E21TAG (5m 21-EMA touch-and-go tag).

These are ADVISORY notification sources: parsed and announced (TTS/push on their own
level_cross.* events) but DELIBERATELY NOT in TRADE_ALERT_SOURCES and NEVER stored, so
they must never publish TradeAlertStoredEvent / reach the qualifier. The full spoken
phrase rides in metadata.label. These tests pin the parse shape, the routing-constant
invariants that keep them off the trade + context paths, and the event mapping.
"""

from constants.alert_sources import (
    INDICATOR_LEVEL_CROSS_SOURCES,
    TRADE_ALERT_SOURCES,
)
from schemas.notifications import EVENT_DEFAULTS, INDICATOR_LEVEL_CROSS_EVENTS
from services.alerts._parser import is_context_alert, parse_trade_alert

# EMAX5|TICKER|DIR|LABEL|PRICE  (no TVID, no trailing JSON)
_CROSS_GOLDEN = "EMAX5|MES1!|bullish|5m golden cross|6520.25"
_CROSS_DEATH = "EMAX5|SPX|bearish|5m death cross|6510"
# E21TAG|TICKER|DIR|LABEL|PRICE
_TAG_BULL = "E21TAG|SPX|bullish|bullish 5m 21 EMA tag|6512.50"


class TestIndicatorLevelCrossRoutingConstants:
    def test_not_trade_alert_sources(self):
        """The hard constraint: these must never enter the qualifier/trade path."""
        assert "EMAX5" not in TRADE_ALERT_SOURCES
        assert "E21TAG" not in TRADE_ALERT_SOURCES

    def test_are_indicator_level_cross_sources(self):
        assert "EMAX5" in INDICATOR_LEVEL_CROSS_SOURCES
        assert "E21TAG" in INDICATOR_LEVEL_CROSS_SOURCES

    def test_not_context_alerts(self):
        """Routed to the trade stream's handler branch, not the context/level stream."""
        assert is_context_alert(_CROSS_GOLDEN) is False
        assert is_context_alert(_TAG_BULL) is False

    def test_event_map_and_defaults(self):
        assert INDICATOR_LEVEL_CROSS_EVENTS["EMAX5"] == "level_cross.ema_cross_5m"
        assert INDICATOR_LEVEL_CROSS_EVENTS["E21TAG"] == "level_cross.spx_ema21_tag"
        # Default posture: speaks (TTS), no push — preserves the old cross announcement.
        for eid in INDICATOR_LEVEL_CROSS_EVENTS.values():
            assert EVENT_DEFAULTS[eid].tts is True
            assert EVENT_DEFAULTS[eid].push is False


class TestIndicatorLevelCrossParse:
    def test_cross_golden_ticker_dir_price_label(self):
        r = parse_trade_alert(_CROSS_GOLDEN)
        assert r["source"] == "EMAX5"
        assert r["ticker"] == "MES"  # MES1! normalized, no TVID consumed
        assert r["direction"] == "bullish"
        assert r["price"] == 6520.25
        assert r["metadata"]["label"] == "5m golden cross"
        assert "alert_tvid" not in r  # no TVID in the payload

    def test_cross_death_maps_bearish(self):
        r = parse_trade_alert(_CROSS_DEATH)
        assert r["ticker"] == "SPX"
        assert r["direction"] == "bearish"
        assert r["price"] == 6510
        assert r["metadata"]["label"] == "5m death cross"

    def test_tag_label_carries_full_spoken_phrase(self):
        r = parse_trade_alert(_TAG_BULL)
        assert r["source"] == "E21TAG"
        assert r["ticker"] == "SPX"
        assert r["direction"] == "bullish"
        assert r["price"] == 6512.50
        assert r["metadata"]["label"] == "bullish 5m 21 EMA tag"
