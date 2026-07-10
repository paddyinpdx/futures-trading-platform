"""`tf:` on a key:value level payload is the chart timeframe, never a level.

_parse_level_alert's key loop ends in `float(value)` + `level_names.get(key, key)`, so
an unguarded `tf:5` mints a level literally named "tf" at price 5.0 and writes it to the
`levels` table. This guard must exist BEFORE rolling-vwap.pine or key-daily-levels.pine
emit the field — they are the only two key:value senders, and the positional payloads are
safe because their length checks are minimums.
"""

from services.alerts._parser import parse_context_alert

_LEVEL_NAMES = {"prh": "prior_rth_high", "prl": "prior_rth_low"}


def _parse(msg: str):
    result = parse_context_alert(msg, _LEVEL_NAMES)
    assert result is not None
    return result


class TestChartTfKey:
    def test_tf_never_becomes_a_level(self):
        parsed = _parse("KDL|MES1!|prh:7595.00|prl:7530.00|tf:5")

        assert "tf" not in parsed["levels"], "tf:5 must not mint a level named 'tf' at 5.0"
        assert sorted(parsed["levels"]) == ["prior_rth_high", "prior_rth_low"]

    def test_tf_is_captured_as_chart_tf(self):
        assert _parse("KDL|MES1!|prh:7595.00|tf:5")["chart_tf"] == "5"

    def test_absent_tf_leaves_chart_tf_unset(self):
        """Payloads predating chartTfLabel. Data, not a legacy code path."""
        assert "chart_tf" not in _parse("KDL|MES1!|prh:7595.00")

    def test_real_levels_survive_alongside_tf(self):
        parsed = _parse("KDL|MES1!|prh:7595.00|prl:7530.00|tf:5")

        assert parsed["levels"]["prior_rth_high"]["price"] == 7595.00
        assert parsed["levels"]["prior_rth_low"]["price"] == 7530.00

    def test_a_non_numeric_tf_token_survives(self):
        """The key:value branch takes the value as-is; _TF_RE gates only positional fields."""
        assert _parse("KDL|MES1!|prh:7595.00|tf:1H")["chart_tf"] == "1H"

    def test_tf_position_in_the_payload_does_not_matter(self):
        first = _parse("KDL|MES1!|tf:5|prh:7595.00")
        assert first["chart_tf"] == "5"
        assert "tf" not in first["levels"]
