"""FVGCBO parser + trailing-JSON metadata tests.

FVGCBO is a peer of FVGREV (compression-breakout continuation). Both carry an
optional trailing ``{…}`` JSON blob (pure-detector gate inputs / reporting keys)
appended as the last pipe segment. Pre-JSON payloads must still parse.
"""

from services.alerts._parser import is_context_alert, parse_trade_alert


def test_fvgcbo_is_a_trade_alert_not_context():
    assert (
        is_context_alert("FVGCBO|128800|MNQ1!|bullish|30640|128800|30604|30612|10:46|1H|5m")
        is False
    )


def test_fvgcbo_parser_core_fields():
    """Core positional fields → direction/price/zone bounds/tvids/TFs."""
    message = "FVGCBO|128800|MNQ1!|bullish|30640|128800|30604|30612|10:46|1H|5m"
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
    assert meta["chart_tf"] == "5m"


def test_fvgcbo_parser_trailing_json_merged():
    """The trailing JSON blob (structural stop + gate inputs) merges into metadata."""
    json_blob = (
        '{"zone_boundary":30612.0,"zone_height":8.0,"b1_body_ratio":0.4,'
        '"b1_range_ratio":0.9,"break_atr":0.5,"atr14":20.0,"coil_high":30610.0,'
        '"coil_low":30600.0,"b1_mid":30605.0,"ema8":30620.0,"brk_rel_vol":1.5,'
        '"coil_rel_vol":0.7}'
    )
    message = f"FVGCBO|128800|MNQ1!|bullish|30640|128800|30604|30612|10:46|1H|5m|{json_blob}"
    meta = parse_trade_alert(message)["metadata"]

    assert meta["zone_boundary"] == 30612.0
    assert meta["b1_body_ratio"] == 0.4
    assert meta["break_atr"] == 0.5
    assert meta["coil_rel_vol"] == 0.7
    # Core fields still present alongside the merged JSON.
    assert meta["zone_low"] == 30604.0
    assert meta["source_tf"] == "1H"


def test_fvgcbo_parser_bearish():
    message = "FVGCBO|128800|MNQ1!|bearish|30001|128800|30030|30060|08:01|1H|5m"
    parsed = parse_trade_alert(message)
    assert parsed["direction"] == "bearish"
    assert parsed["metadata"]["zone_low"] == 30030.0
    assert parsed["metadata"]["zone_high"] == 30060.0


def test_fvgrev_trailing_json_merged_and_extreme_recovered():
    """FVGREV with a trailing JSON blob: gate inputs merge, extreme recovered."""
    json_blob = (
        '{"was_ec":true,"zone_dist":12.5,"zone_height":8.0,"nearest_same_dist":0.0,'
        '"nearest_opp_dist":45.0,"nearest_opp_depth":30.0,"slope_deg":18.2,'
        '"confirm_rel_vol":1.3}'
    )
    message = (
        "FVGREV|038760|MNQ1!|bullish|30640|Demand zone reversal|30609|30604|30612|"
        f"10:46|128800|1H|final|5m|13|{json_blob}"
    )
    meta = parse_trade_alert(message)["metadata"]

    assert meta["was_ec"] is True
    assert meta["zone_dist"] == 12.5
    assert meta["nearest_opp_dist"] == 45.0
    assert meta["slope_deg"] == 18.2
    assert meta["confirm_rel_vol"] == 1.3
    # extreme recovered from positional p[4]; core fields intact.
    assert meta["extreme"] == 30609.0
    assert meta["zone_age_min"] == 13
    assert meta["zone_low"] == 30604.0
    assert meta["chart_tf"] == "5m"


def test_fvgrev_extreme_recovered_without_json():
    """extreme is recovered positionally even on a pre-JSON payload."""
    message = "FVGREV|MNQ|bullish|30240.75|FVGREV|30180.50|29950.0|29980.0|10:00|164800|1H"
    meta = parse_trade_alert(message)["metadata"]
    assert meta["extreme"] == 30180.50


def test_fvgrev_pre_json_payload_has_no_enrichment_keys():
    """A payload without the trailing blob carries no JSON keys (no crash)."""
    message = "FVGREV|MNQ|bullish|30240.75|FVGREV|30180.50|29950.0|29980.0|10:00|164800|1H"
    meta = parse_trade_alert(message)["metadata"]
    assert "was_ec" not in meta
    assert "zone_dist" not in meta
