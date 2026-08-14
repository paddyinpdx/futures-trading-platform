"""
Unit tests for the value-area tag sources (volume-profile-hd.pine PDVATAG/ONVATAG).

PDVATAG (prior-RTH value area) and ONVATAG (prior-ON value area, RTH only) are ADVISORY
notification sources: the indicator fires once per session (arm-then-tag) when price first tags
a prior value-area edge, and Keryx gates TTS + push PER SOURCE on that source's own
trade_alerts.<source> event (via event_for_source). Both are DELIBERATELY NOT in
TRADE_ALERT_SOURCES and NEVER stored, so they must never publish TradeAlertStoredEvent / reach
the qualifier. The tagged side (vah/val) rides in the payload and only shapes the spoken phrase.
These tests pin the parse shape, the routing-constant invariants, and the per-source defaults.
"""

from constants.alert_sources import (
    TRADE_ALERT_SOURCES,
    VALUE_AREA_TAG_SOURCES,
)
from schemas.notifications import EVENT_DEFAULTS, event_for_source
from services.alerts._parser import is_context_alert, parse_trade_alert

# SRC|TICKER|SIDE|PRICE  (no TVID, no trailing JSON)
_PDVA_VAH = "PDVATAG|MES1!|vah|5012.25"
_PDVA_VAL = "PDVATAG|MNQ1!|val|18000.5"
_ONVA_VAH = "ONVATAG|MES1!|vah|5000"
_ONVA_VAL = "ONVATAG|MNQ1!|val|17888.25"


class TestValueAreaTagRoutingConstants:
    def test_not_trade_alert_sources(self):
        """The hard constraint: neither source enters the qualifier/trade path."""
        assert "PDVATAG" not in TRADE_ALERT_SOURCES
        assert "ONVATAG" not in TRADE_ALERT_SOURCES

    def test_are_value_area_tag_sources(self):
        assert "PDVATAG" in VALUE_AREA_TAG_SOURCES
        assert "ONVATAG" in VALUE_AREA_TAG_SOURCES

    def test_not_context_alert(self):
        """Routed to the trade stream's handler branch, not the context/level stream."""
        assert is_context_alert(_PDVA_VAH) is False
        assert is_context_alert(_ONVA_VAL) is False

    def test_event_ids_resolve_per_source(self):
        assert event_for_source("PDVATAG") == "trade_alerts.pdvatag"
        assert event_for_source("ONVATAG") == "trade_alerts.onvatag"

    def test_defaults_are_tts_plus_push(self):
        for eid in ("trade_alerts.pdvatag", "trade_alerts.onvatag"):
            assert EVENT_DEFAULTS[eid].tts is True
            assert EVENT_DEFAULTS[eid].push is True


class TestValueAreaTagParse:
    def test_prior_day_vah(self):
        r = parse_trade_alert(_PDVA_VAH)
        assert r["source"] == "PDVATAG"
        assert r["ticker"] == "MES"  # MES1! normalized, no TVID consumed
        assert r["price"] == 5012.25
        assert r["metadata"]["side"] == "vah"
        assert "alert_tvid" not in r  # no TVID in the payload

    def test_prior_day_val(self):
        r = parse_trade_alert(_PDVA_VAL)
        assert r["ticker"] == "MNQ"
        assert r["price"] == 18000.5
        assert r["metadata"]["side"] == "val"

    def test_overnight_vah(self):
        r = parse_trade_alert(_ONVA_VAH)
        assert r["source"] == "ONVATAG"
        assert r["price"] == 5000
        assert r["metadata"]["side"] == "vah"

    def test_overnight_val(self):
        r = parse_trade_alert(_ONVA_VAL)
        assert r["source"] == "ONVATAG"
        assert r["price"] == 17888.25
        assert r["metadata"]["side"] == "val"
