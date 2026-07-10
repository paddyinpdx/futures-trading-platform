"""ADZX — PB Weighted AD zero-line cross alerts (informational, TTS-only).

Covers the wire-payload parse and the TTS / push phrasing for the four shapes:
weighted-only, unweighted-only, composite-agree, composite-divergent.
"""

from datetime import datetime, timezone

from constants.coverage import REGISTRY, heartbeat_wire_token
from domain.types import TradeAlertMetadataDict
from events.types import TradeAlertStoredEvent
from services.alerts._parser import parse_trade_alert
from services.data_availability import TTS_ONLY_SOURCES
from subscribers.price_subscriber import _adzx_push, _adzx_tts


def _parse(msg: str):
    return parse_trade_alert(msg)


def _event(direction: str, price: float, metadata: TradeAlertMetadataDict) -> TradeAlertStoredEvent:
    return TradeAlertStoredEvent(
        alert_id="a1",
        ticker="SPX",
        source="ADZX",
        message="",
        direction=direction,
        price=price,
        icons="",
        timestamp=datetime.now(timezone.utc),
        metadata=metadata,
    )


# --- parser ----------------------------------------------------------------


def test_parse_weighted_cross():
    p = _parse("ADZX|025500|SPX|bullish|6005.25|weighted|3.10|-1.45|5|2026-06-02T06:30:05")
    assert p["source"] == "ADZX"
    assert p["ticker"] == "SPX"
    assert p["direction"] == "bullish"
    assert p["price"] == 6005.25
    meta = p["metadata"]
    assert meta["line"] == "weighted"
    assert meta["weighted_ad"] == 3.10
    assert meta["unweighted_ad"] == -1.45
    assert meta["chart_tf"] == "5"


def test_parse_unweighted_cross():
    p = _parse("ADZX|035100|SPX|bearish|5998.50|unweighted|2.80|-0.60|5|2026-06-02T06:30:05")
    assert p["direction"] == "bearish"
    assert p["metadata"]["line"] == "unweighted"


def test_parse_composite():
    p = _parse("ADZX|040800|SPX|bullish|6010.00|both|1.90|1.20|5|2026-06-02T06:30:05")
    assert p["metadata"]["line"] == "both"
    assert p["metadata"]["weighted_ad"] == 1.90
    assert p["metadata"]["unweighted_ad"] == 1.20


def test_parse_tolerates_missing_trailing_fields():
    # chart_tf / run_iso absent — still parses direction + price + line.
    p = _parse("ADZX|040800|SPX|bearish|5990.00|weighted")
    assert p["direction"] == "bearish"
    assert p["price"] == 5990.00
    assert p["metadata"]["line"] == "weighted"
    assert "chart_tf" not in p["metadata"]


# --- TTS --------------------------------------------------------------------


def test_tts_weighted():
    msg = _adzx_tts(
        _event("bullish", 6005.25, {"line": "weighted", "weighted_ad": 3.1, "unweighted_ad": -1.45})
    )
    assert msg == "Weighted A.D. bullish zero cross on SPX."


def test_tts_unweighted():
    msg = _adzx_tts(
        _event("bearish", 5998.5, {"line": "unweighted", "weighted_ad": 2.8, "unweighted_ad": -0.6})
    )
    assert msg == "Unweighted A.D. bearish zero cross on SPX."


def test_tts_composite_agree():
    msg = _adzx_tts(
        _event("bullish", 6010.0, {"line": "both", "weighted_ad": 1.9, "unweighted_ad": 1.2})
    )
    assert msg == "Weighted and unweighted A.D. bullish zero cross on SPX."


def test_tts_composite_divergent():
    msg = _adzx_tts(
        _event("bullish", 6010.75, {"line": "both", "weighted_ad": 0.85, "unweighted_ad": -0.40})
    )
    assert msg == (
        "Weighted and unweighted A.D. divergent zero cross on SPX — "
        "weighted bullish, unweighted bearish."
    )


# --- push -------------------------------------------------------------------


def test_push_weighted():
    title, body = _adzx_push(
        _event("bullish", 6005.25, {"line": "weighted", "weighted_ad": 3.1, "unweighted_ad": -1.5})
    )
    assert title == "SPX — Weighted AD bullish zero cross @ 6005.25"
    assert body == "wtd +3.1 · unwtd -1.5"


def test_push_divergent_names_each_direction():
    title, body = _adzx_push(
        _event("bullish", 6010.75, {"line": "both", "weighted_ad": 0.9, "unweighted_ad": -0.40})
    )
    assert title == "SPX — Divergent AD zero cross @ 6010.75"
    assert body == "wtd bullish +0.9 · unwtd bearish -0.4"


# --- registration (health widget + TTS-only routing) ------------------------


def test_adzx_is_registered_informational_only():
    # Informational TTS-only path — never a trade-opening source.
    assert "ADZX" in TTS_ONLY_SOURCES
    # Attested by the weighted-ad heartbeat (wire token PB_WEIGHTED_AD), SPX 5m.
    adzx = next(s for s in REGISTRY if s.alert == "ADZX")
    assert adzx.indicator == "weighted-ad"
    assert adzx.attestation == "heartbeat"
    assert adzx.tickers == frozenset({"SPX"})
    assert adzx.chart_tf == "5"
    assert heartbeat_wire_token("weighted-ad") == "PB_WEIGHTED_AD"


def test_adzx_routes_to_trade_stream():
    # TTS-only sources still ride the TRADE stream (handle_trade_alert routes
    # them); they're only "TTS-only" in the qualifier short-circuit sense.
    # Both routing whitelists must include ADZX or the webhook publishes it to
    # the level/context stream and the context parser warns "unknown context
    # alert type" (the 2026-06-03 prod regression).
    from shared.alert_constants import TRADE_ALERT_SOURCES, get_alert_type

    from services.alerts._parser import is_context_alert

    assert "ADZX" in TRADE_ALERT_SOURCES
    assert get_alert_type("ADZX|044400|SPX|bearish|7562.85|unweighted|-127.32|-11|5|x") == "trade"
    assert is_context_alert("ADZX|044400|SPX|bearish|7562.85|unweighted|-127.32|-11|5|x") is False
