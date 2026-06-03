"""
Tests that the FVGREV parser surfaces zone_low/zone_high in metadata.

Zone bounds are needed for zone-anchored stop loss resolution.
"""


def test_fvgrev_parser_extracts_zone_bounds():
    """FVGREV payload fields 5/6 (zone_low/zone_high) end up in metadata."""
    from services.alerts._parser import parse_trade_alert

    # Format: SOURCE|TICKER|DIR|ENTRY|REASON|EXTREME|ZONE_LOW|ZONE_HIGH|CONFIRM_TIME|...
    message = "FVGREV|MNQ|bullish|30240.75|FVGREV|30180.50|29950.0|29980.0|10:00|164800|1H"
    parsed = parse_trade_alert(message)

    assert parsed["source"] == "FVGREV"
    assert parsed["ticker"] == "MNQ"
    assert parsed["direction"] == "bullish"
    meta = parsed["metadata"]
    assert meta is not None
    assert meta["zone_low"] == 29950.0
    assert meta["zone_high"] == 29980.0
    assert meta["confirm_time"] == "10:00"
    assert meta["source_tf"] == "1H"


def test_fvgrev_parser_zone_bounds_short():
    """Bearish FVGREV alert: zone bounds parsed identically."""
    from services.alerts._parser import parse_trade_alert

    message = "FVGREV|MNQ|bearish|30240.75|FVGREV|30295.25|30263.50|30295.25|20:00|164800|1H"
    parsed = parse_trade_alert(message)

    meta = parsed["metadata"]
    assert meta["zone_low"] == 30263.50
    assert meta["zone_high"] == 30295.25


def test_fvgrev_parser_extracts_zone_age_min():
    """fvg.pine payload with ageMin (p[12], before runStartIso) → metadata.zone_age_min."""
    from services.alerts._parser import parse_trade_alert

    # FVGREV|alertId|ticker|dir|entry|reason|extreme|zoneLow|zoneHigh|confirmTs|zoneTvid|htf|final|chartTf|ageMin|runStartIso
    message = "FVGREV|038760|MNQ1!|bullish|30640|Demand zone reversal|30609|30604|30612|10:46|128800|1H|final|1|13|2026-06-02T13:01:31"
    parsed = parse_trade_alert(message)

    meta = parsed["metadata"]
    assert meta["zone_age_min"] == 13
    # Existing fields unaffected by the inserted field.
    assert meta["zone_low"] == 30604.0
    assert meta["source_tf"] == "1H"
    assert parsed["zone_tvid"] == "128800"


def test_fvgrev_parser_zone_age_min_unknown_sentinel():
    """-1 sentinel (indicator couldn't resolve formTime) round-trips as -1."""
    from services.alerts._parser import parse_trade_alert

    message = "FVGREV|038760|MNQ1!|bearish|30001|Supply zone reversal|30031|30031|30113|08:01|128800|1H|final|1|-1|2026-06-02T13:01:31"
    parsed = parse_trade_alert(message)

    assert parsed["metadata"]["zone_age_min"] == -1


def test_fvgrev_parser_pre_age_payload_has_no_zone_age():
    """Older payload (runStartIso at p[12], no ageMin) parses without zone_age_min."""
    from services.alerts._parser import parse_trade_alert

    message = "FVGREV|038760|MNQ1!|bullish|30640|Demand zone reversal|30609|30604|30612|10:46|128800|1H|final|1|2026-06-02T13:01:31"
    parsed = parse_trade_alert(message)

    assert "zone_age_min" not in parsed["metadata"]
