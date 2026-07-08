"""
Unit tests for the IB-Related Forecast notification source IBFX (key-daily-levels.pine
IB cockpit).

IBFX is an ADVISORY notification source: parsed and announced (TTS/push on its own
trade_alerts.ibfx event) but DELIBERATELY NOT in TRADE_ALERT_SOURCES and NEVER stored,
so it must never publish TradeAlertStoredEvent / reach the qualifier. The full spoken
forecast phrase rides in metadata.label. The payload carries a 10-digit yyMMddHHmm tvid
that _detect_tvid strips, leaving the level-cross field shape (TICKER|DIR|LABEL|PRICE).
These tests pin the parse shape, the routing-constant invariants that keep it off the
trade + context paths, and the event mapping/default.
"""

from constants.alert_sources import (
    IB_FORECAST_SOURCES,
    TRADE_ALERT_SOURCES,
)
from schemas.notifications import EVENT_DEFAULTS, event_for_source
from services.alerts._parser import is_context_alert, parse_trade_alert

# IBFX|tvid(yyMMddHHmm)|TICKER|DIR|LABEL|PRICE  (tvid stripped by _detect_tvid).
# LABEL is the terse spoken phrase ("<size> initial balance, <body>[ at <price>]"); Keryx
# prepends the ticker at announce time.
_FADE_SHORT = (
    "IBFX|2607071005|MES1!|down|"
    "narrow initial balance, a look above has failed, expect a fade short at 6482|6482.0"
)
_LOOK_UP = (
    "IBFX|2607071005|SPX|up|"
    "narrow initial balance, an early look above, expect a failed look and fade at 6524|6524"
)
_NO_COMMIT = (
    "IBFX|2607071005|MNQ1!|flat|"
    "wide initial balance, still no look above or below, expect a balance day|24000.0"
)


class TestIbForecastRoutingConstants:
    def test_not_trade_alert_sources(self):
        """The hard constraint: IBFX must never enter the qualifier/trade path."""
        assert "IBFX" not in TRADE_ALERT_SOURCES

    def test_is_ib_forecast_source(self):
        assert "IBFX" in IB_FORECAST_SOURCES

    def test_not_context_alerts(self):
        """Routed to the trade stream's handler branch, not the context/level stream."""
        assert is_context_alert(_FADE_SHORT) is False
        assert is_context_alert(_NO_COMMIT) is False

    def test_event_map_and_default(self):
        assert event_for_source("IBFX") == "trade_alerts.ibfx"
        # Default posture: speaks (TTS), no push — TTS-only advisory.
        ev = EVENT_DEFAULTS["trade_alerts.ibfx"]
        assert ev.tts is True
        assert ev.push is False


class TestIbForecastParse:
    def test_fade_short_ticker_dir_price_label(self):
        r = parse_trade_alert(_FADE_SHORT)
        assert r["source"] == "IBFX"
        assert r["ticker"] == "MES"  # MES1! normalized, tvid consumed
        assert r["direction"] == "down"
        assert r["price"] == 6482.0
        assert r["metadata"]["label"] == (
            "narrow initial balance, a look above has failed, expect a fade short at 6482"
        )

    def test_look_up_label_carries_full_phrase(self):
        r = parse_trade_alert(_LOOK_UP)
        assert r["source"] == "IBFX"
        assert r["ticker"] == "SPX"
        assert r["direction"] == "up"
        assert r["price"] == 6524
        assert r["metadata"]["label"] == (
            "narrow initial balance, an early look above, expect a failed look and fade at 6524"
        )

    def test_no_commit_flat_direction(self):
        r = parse_trade_alert(_NO_COMMIT)
        assert r["ticker"] == "MNQ"
        assert r["direction"] == "flat"
        assert r["price"] == 24000.0
        assert "expect a balance day" in r["metadata"]["label"]
