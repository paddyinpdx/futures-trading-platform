"""
Unit tests for the range-bias flip notification source (range-bias.pine RBFLIP).

RBFLIP is an ADVISORY notification source: the indicator fires one alert per sticky-range
bias flip on a fixed TF set (1/3/5/15/60/120/240m), and Keryx gates TTS + push PER TF on
that TF's own trade_alerts.range_bias_flip_<tf>m event. It is DELIBERATELY NOT in
TRADE_ALERT_SOURCES and NEVER stored, so it must never publish TradeAlertStoredEvent /
reach the qualifier. TF + direction ride in the payload. These tests pin the parse shape,
the routing-constant invariants that keep it off the trade + context paths, and the per-TF
event mapping + defaults.
"""

from constants.alert_sources import (
    RANGE_BIAS_FLIP_SOURCES,
    TRADE_ALERT_SOURCES,
)
from schemas.notifications import (
    EVENT_DEFAULTS,
    RANGE_BIAS_FLIP_EVENTS,
    RANGE_BIAS_FLIP_TFS,
)
from services.alerts._parser import is_context_alert, parse_trade_alert

# RBFLIP|TICKER|DIR|TF|PRICE  (no TVID, no trailing JSON)
_FLIP_UP_60 = "RBFLIP|MES1!|up|60|5012.25"
_FLIP_DOWN_15 = "RBFLIP|MNQ1!|down|15|18000.5"
_FLIP_UP_240 = "RBFLIP|MES1!|up|240|5000"


class TestRangeBiasFlipRoutingConstants:
    def test_not_trade_alert_sources(self):
        """The hard constraint: RBFLIP must never enter the qualifier/trade path."""
        assert "RBFLIP" not in TRADE_ALERT_SOURCES

    def test_is_range_bias_flip_source(self):
        assert "RBFLIP" in RANGE_BIAS_FLIP_SOURCES

    def test_not_context_alert(self):
        """Routed to the trade stream's handler branch, not the context/level stream."""
        assert is_context_alert(_FLIP_UP_60) is False
        assert is_context_alert(_FLIP_DOWN_15) is False

    def test_event_map_covers_every_alerted_tf(self):
        assert set(RANGE_BIAS_FLIP_EVENTS) == set(RANGE_BIAS_FLIP_TFS)
        for tf in RANGE_BIAS_FLIP_TFS:
            assert RANGE_BIAS_FLIP_EVENTS[tf] == f"trade_alerts.range_bias_flip_{tf}m"

    def test_defaults_are_tts_plus_push(self):
        """Operator on/off; "on" = TTS + push for that TF."""
        for eid in RANGE_BIAS_FLIP_EVENTS.values():
            assert EVENT_DEFAULTS[eid].tts is True
            assert EVENT_DEFAULTS[eid].push is True


class TestRangeBiasFlipParse:
    def test_flip_up_ticker_dir_tf_price(self):
        r = parse_trade_alert(_FLIP_UP_60)
        assert r["source"] == "RBFLIP"
        assert r["ticker"] == "MES"  # MES1! normalized, no TVID consumed
        assert r["direction"] == "up"
        assert r["price"] == 5012.25
        assert r["metadata"]["tf"] == "60"
        assert "alert_tvid" not in r  # no TVID in the payload

    def test_flip_down_carries_tf_and_dir(self):
        r = parse_trade_alert(_FLIP_DOWN_15)
        assert r["ticker"] == "MNQ"
        assert r["direction"] == "down"
        assert r["price"] == 18000.5
        assert r["metadata"]["tf"] == "15"

    def test_flip_high_tf(self):
        r = parse_trade_alert(_FLIP_UP_240)
        assert r["direction"] == "up"
        assert r["price"] == 5000
        assert r["metadata"]["tf"] == "240"
