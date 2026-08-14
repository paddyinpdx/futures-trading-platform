"""
Unit tests for the range-bias aligned entry-flip source (range-bias.pine RBALIGN).

RBALIGN is an ADVISORY notification source: the indicator fires one alert when an entry TF
(15/10/5/3m) flips into the direction of an HTF range (240/120/60/30m), and Keryx gates TTS +
push PER HTF range on that range's own trade_alerts.range_bias_align_<htf>m event. It is
DELIBERATELY NOT in TRADE_ALERT_SOURCES and NEVER stored, so it must never publish
TradeAlertStoredEvent / reach the qualifier. HTF + entry TF + retrace depth + direction ride in
the payload (depth is never gated). These tests pin the parse shape, the routing-constant
invariants that keep it off the trade + context paths, and the per-HTF event mapping + defaults.
"""

from constants.alert_sources import (
    RANGE_BIAS_ALIGN_SOURCES,
    TRADE_ALERT_SOURCES,
)
from schemas.notifications import (
    EVENT_DEFAULTS,
    RANGE_BIAS_ALIGN_EVENTS,
    RANGE_BIAS_ALIGN_HTFS,
)
from services.alerts._parser import is_context_alert, parse_trade_alert

# RBALIGN|TICKER|DIR|HTF|ENTRYTF|DEPTH  (no TVID, no trailing JSON, NO price)
_ALIGN_UP_60 = "RBALIGN|MES1!|up|60|5|27"
_ALIGN_DOWN_240 = "RBALIGN|MNQ1!|down|240|15|56"
_ALIGN_UP_30 = "RBALIGN|MES1!|up|30|3|10"


class TestRangeBiasAlignRoutingConstants:
    def test_not_trade_alert_sources(self):
        """The hard constraint: RBALIGN must never enter the qualifier/trade path."""
        assert "RBALIGN" not in TRADE_ALERT_SOURCES

    def test_is_range_bias_align_source(self):
        assert "RBALIGN" in RANGE_BIAS_ALIGN_SOURCES

    def test_not_context_alert(self):
        """Routed to the trade stream's handler branch, not the context/level stream."""
        assert is_context_alert(_ALIGN_UP_60) is False
        assert is_context_alert(_ALIGN_DOWN_240) is False

    def test_event_map_covers_every_htf(self):
        assert set(RANGE_BIAS_ALIGN_EVENTS) == set(RANGE_BIAS_ALIGN_HTFS)
        for htf in RANGE_BIAS_ALIGN_HTFS:
            assert RANGE_BIAS_ALIGN_EVENTS[htf] == f"trade_alerts.range_bias_align_{htf}m"

    def test_defaults_are_tts_plus_push(self):
        """Operator on/off; "on" = TTS + push for that HTF range."""
        for eid in RANGE_BIAS_ALIGN_EVENTS.values():
            assert EVENT_DEFAULTS[eid].tts is True
            assert EVENT_DEFAULTS[eid].push is True


class TestRangeBiasAlignParse:
    def test_align_up_carries_all_fields(self):
        r = parse_trade_alert(_ALIGN_UP_60)
        assert r["source"] == "RBALIGN"
        assert r["ticker"] == "MES"  # MES1! normalized, no TVID consumed
        assert r["direction"] == "up"
        assert r["metadata"]["htf"] == "60"
        assert r["metadata"]["entry_tf"] == "5"
        assert r["metadata"]["depth"] == "27"
        assert "alert_tvid" not in r  # no TVID in the payload

    def test_align_down_high_htf(self):
        r = parse_trade_alert(_ALIGN_DOWN_240)
        assert r["ticker"] == "MNQ"
        assert r["direction"] == "down"
        assert r["metadata"]["htf"] == "240"
        assert r["metadata"]["entry_tf"] == "15"
        assert r["metadata"]["depth"] == "56"

    def test_align_shallow_htf(self):
        r = parse_trade_alert(_ALIGN_UP_30)
        assert r["direction"] == "up"
        assert r["metadata"]["htf"] == "30"
        assert r["metadata"]["entry_tf"] == "3"
        assert r["metadata"]["depth"] == "10"
