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
