"""Source-prefix routing guards for CSV backfill (alerts_backfill.SOURCE_TO_TYPE).

In auto-detect mode an unmapped source skips the row with an "Unknown source
prefix" error rather than ingesting it. A trade source missing from
SOURCE_TO_TYPE therefore silently drops its rows in mixed CSVs — the same
drift class that stranded FVGCBO in the live handler. The trade half of the
map is derived from TRADE_ALERT_SOURCES; these tests pin that derivation and
the hand-listed level/zone/proximity rows.
"""

from __future__ import annotations

from constants.alert_sources import TRADE_ALERT_SOURCES
from routers.alerts_backfill import SOURCE_TO_TYPE, detect_type_from_source_prefix


def test_every_trade_source_routes_to_trade_alerts():
    """Each TRADE_ALERT_SOURCES source must map to trade_alerts (no drift)."""
    for source in sorted(TRADE_ALERT_SOURCES):
        assert SOURCE_TO_TYPE.get(source) == "trade_alerts", (
            f"{source} is a trade source but does not backfill to trade_alerts — "
            f"SOURCE_TO_TYPE drifted from TRADE_ALERT_SOURCES"
        )


def test_previously_missing_tts_only_sources_now_route():
    """The six sources the hand-list omitted now auto-detect as trade_alerts."""
    for source in ("ADZX", "POCHVNTAG", "SMCREV", "VIX_SMT", "VMVTREG", "VMVTREV"):
        msg = f"2026-06-10T09:45:00,{source}|MNQ1!|bullish|28500.00"
        assert detect_type_from_source_prefix(msg) == "trade_alerts", (
            f"{source} should auto-detect as a trade alert"
        )


def test_context_sources_route_to_their_tables():
    """Levels/zones/proximity prefixes keep their hand-listed routing."""
    assert SOURCE_TO_TYPE["MA"] == "levels"
    assert SOURCE_TO_TYPE["KDL"] == "levels"
    assert SOURCE_TO_TYPE["FVGNEW"] == "zones"
    assert SOURCE_TO_TYPE["SUP"] == "zones"
    assert SOURCE_TO_TYPE["LVLALERT"] == "level_alerts"


def test_unknown_source_returns_none():
    """An unrecognized prefix returns None so the caller skips the row."""
    assert detect_type_from_source_prefix("2026-06-10T09:45:00,NOPE|MNQ1!|x|1") is None
