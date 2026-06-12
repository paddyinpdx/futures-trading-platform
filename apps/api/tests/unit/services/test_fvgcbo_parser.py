"""FVGCBO parser + trailing-JSON metadata tests.

FVGCBO is a peer of FVGREV (compression-breakout continuation). Zone bounds +
the compression/breakout gate inputs ride in the trailing ``{…}`` JSON blob (the
last pipe segment); the pipe carries only execution essentials.

New format:
  FVGCBO|tvid|ticker|dir|entry|zone_tvid|confirm_ts|source_tf|chart_tf|{json}
"""

from services.alerts._parser import is_context_alert, parse_trade_alert

_CBO_JSON = (
    '{"zone_low":30604.0,"zone_high":30612.0,"b1_body_ratio":0.4,'
    '"b1_range_ratio":0.9,"break_atr":0.5,"atr14":20.0,"coil_high":30610.0,'
    '"coil_low":30600.0,"b1_mid":30605.0,"ema8":30620.0,"brk_rel_vol":1.5,'
    '"coil_rel_vol":0.7}'
)


def test_fvgcbo_is_a_trade_alert_not_context():
    assert (
        is_context_alert(f"FVGCBO|128800|MNQ1!|bullish|30640|128800|10:46|1H|5|{_CBO_JSON}")
        is False
    )


def test_fvgcbo_parser_core_fields():
    """Core pipe fields → direction/price/tvids/TFs; zone bounds come from JSON."""
    message = f"FVGCBO|128800|MNQ1!|bullish|30640|128800|10:46|1H|5|{_CBO_JSON}"
    parsed = parse_trade_alert(message)

    assert parsed["source"] == "FVGCBO"
    assert parsed["ticker"] == "MNQ"
    assert parsed["direction"] == "bullish"
    assert parsed["price"] == 30640.0
    assert parsed["pattern_type"] == "compression_breakout"
    assert parsed["alert_tvid"] == "128800"
    assert parsed["zone_tvid"] == "128800"
    meta = parsed["metadata"]
    assert meta["zone_low"] == 30604.0
    assert meta["zone_high"] == 30612.0
    assert meta["confirm_time"] == "10:46"
    assert meta["source_tf"] == "1H"
    assert meta["chart_tf"] == "5"


def test_fvgcbo_parser_trailing_json_merged():
    """The trailing JSON (zone bounds + gate inputs) merges into metadata."""
    message = f"FVGCBO|128800|MNQ1!|bullish|30640|128800|10:46|1H|5|{_CBO_JSON}"
    meta = parse_trade_alert(message)["metadata"]

    assert meta["b1_body_ratio"] == 0.4
    assert meta["break_atr"] == 0.5
    assert meta["coil_rel_vol"] == 0.7
    assert meta["zone_low"] == 30604.0
    assert meta["source_tf"] == "1H"


def test_fvgcbo_parser_bearish():
    json_blob = '{"zone_low":30030.0,"zone_high":30060.0,"b1_body_ratio":0.4}'
    message = f"FVGCBO|128800|MNQ1!|bearish|30001|128800|08:01|1H|5|{json_blob}"
    parsed = parse_trade_alert(message)
    assert parsed["direction"] == "bearish"
    assert parsed["metadata"]["zone_low"] == 30030.0
    assert parsed["metadata"]["zone_high"] == 30060.0


def test_fvgrev_trailing_json_merged_and_extreme_recovered():
    """FVGREV with a trailing JSON: zone bounds + gate inputs merge, extreme recovered."""
    json_blob = (
        '{"zone_low":30604.0,"zone_high":30612.0,"zone_age_min":13,"gated":false,'
        '"gate_reason":null,"was_ec":true,"zone_dist":12.5,"nearest_same_dist":0.0,'
        '"nearest_opp_dist":45.0,"nearest_opp_depth":30.0,"slope_deg":18.2,'
        '"confirm_rel_vol":1.3}'
    )
    message = (
        "FVGREV|038760|MNQ1!|bullish|30640|Demand zone reversal|30609|"
        f"10:46|128800|1H|final|5|{json_blob}"
    )
    meta = parse_trade_alert(message)["metadata"]

    assert meta["was_ec"] is True
    assert meta["zone_dist"] == 12.5
    assert meta["nearest_opp_dist"] == 45.0
    assert meta["slope_deg"] == 18.2
    assert meta["confirm_rel_vol"] == 1.3
    assert meta["extreme"] == 30609.0
    assert meta["zone_age_min"] == 13
    assert meta["zone_low"] == 30604.0
    assert meta["chart_tf"] == "5"


def test_fvgrev_no_json_payload_parses():
    """A payload without the trailing blob still parses (no zone-enrichment keys)."""
    message = (
        "FVGREV|038760|MNQ1!|bullish|30240.75|Demand zone reversal|30180.50|10:00|164800|1H|final|5"
    )
    meta = parse_trade_alert(message)["metadata"]
    assert "was_ec" not in meta
    assert "zone_low" not in meta
    # extreme is still recovered from positional p[4].
    assert meta["extreme"] == 30180.50
