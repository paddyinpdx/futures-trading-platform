"""
FVGREV parser: zone bounds / age / gated now arrive via the trailing JSON blob
(they moved out of the pipe). The pipe carries only execution essentials.

New format:
  FVGREV|tvid|ticker|dir|entry|reason|extreme|confirm_ts|zone_tvid|source_tf|final|chart_tf|{json}
"""


def _bull(json_blob: str) -> str:
    return (
        "FVGREV|164800|MNQ|bullish|30240.75|Demand zone reversal|30180.50|"
        "10:00|164800|1H|final|5|" + json_blob
    )


def test_fvgrev_parser_extracts_zone_bounds():
    """FVGREV trailing-JSON zone_low/zone_high end up in metadata."""
    from services.alerts._parser import parse_trade_alert

    parsed = parse_trade_alert(
        _bull(
            '{"zone_low":29950.0,"zone_high":29980.0,"zone_age_min":12,"gated":false,"gate_reason":null}'
        )
    )

    assert parsed["source"] == "FVGREV"
    assert parsed["ticker"] == "MNQ"
    assert parsed["direction"] == "bullish"
    meta = parsed["metadata"]
    assert meta is not None
    assert meta["zone_low"] == 29950.0
    assert meta["zone_high"] == 29980.0
    assert meta["confirm_time"] == "10:00"
    assert meta["source_tf"] == "1H"
    assert meta["chart_tf"] == "5"
    assert meta["extreme"] == 30180.50
    assert parsed["zone_tvid"] == "164800"


def test_fvgrev_parser_zone_bounds_short():
    """Bearish FVGREV: zone bounds parsed identically from JSON."""
    from services.alerts._parser import parse_trade_alert

    message = (
        "FVGREV|164800|MNQ|bearish|30240.75|Supply zone reversal|30295.25|"
        "20:00|164800|1H|final|5|"
        '{"zone_low":30263.50,"zone_high":30295.25,"zone_age_min":5,"gated":false,"gate_reason":null}'
    )
    meta = parse_trade_alert(message)["metadata"]
    assert meta["zone_low"] == 30263.50
    assert meta["zone_high"] == 30295.25


def test_fvgrev_parser_extracts_zone_age_min():
    """zone_age_min now arrives via the trailing JSON."""
    from services.alerts._parser import parse_trade_alert

    meta = parse_trade_alert(
        _bull(
            '{"zone_low":30604.0,"zone_high":30612.0,"zone_age_min":13,"gated":false,"gate_reason":null}'
        )
    )["metadata"]
    assert meta["zone_age_min"] == 13
    assert meta["zone_low"] == 30604.0
    assert meta["source_tf"] == "1H"


def test_fvgrev_parser_zone_age_min_unknown_sentinel():
    """-1 sentinel (indicator couldn't resolve formTime) round-trips as -1."""
    from services.alerts._parser import parse_trade_alert

    meta = parse_trade_alert(
        _bull(
            '{"zone_low":30031.0,"zone_high":30113.0,"zone_age_min":-1,"gated":false,"gate_reason":null}'
        )
    )["metadata"]
    assert meta["zone_age_min"] == -1


def test_fvgrev_parser_gated_flag_and_reason():
    """A gated FVGREV surfaces gated=True + gate_reason for approval routing."""
    from services.alerts._parser import parse_trade_alert

    meta = parse_trade_alert(
        _bull(
            '{"zone_low":29950.0,"zone_high":29980.0,"zone_age_min":8,"gated":true,"gate_reason":"opp_zone,zone_dist"}'
        )
    )["metadata"]
    assert meta["gated"] is True
    assert meta["gate_reason"] == "opp_zone,zone_dist"


def test_fvgrev_parser_ungated_flag():
    """An ungated FVGREV carries gated=False (gate_reason null)."""
    from services.alerts._parser import parse_trade_alert

    meta = parse_trade_alert(
        _bull(
            '{"zone_low":29950.0,"zone_high":29980.0,"zone_age_min":8,"gated":false,"gate_reason":null}'
        )
    )["metadata"]
    assert meta["gated"] is False
    assert meta["gate_reason"] is None


def test_fvgrev_parser_omits_zone_age_when_absent():
    """A JSON without zone_age_min leaves it out of metadata (all JSON keys optional)."""
    from services.alerts._parser import parse_trade_alert

    meta = parse_trade_alert(_bull('{"zone_low":30604.0,"zone_high":30612.0}'))["metadata"]
    assert "zone_age_min" not in meta
