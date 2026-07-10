"""`tf:` on a key:value level payload is the chart timeframe, never a level.

_parse_level_alert's key loop ends in `float(value)` + `level_names.get(key, key)`, so
an unguarded `tf:5` mints a level literally named "tf" at price 5.0 and writes it to the
`levels` table. This guard must exist BEFORE rolling-vwap.pine or key-daily-levels.pine
emit the field — they are the only two key:value senders, and the positional payloads are
safe because their length checks are minimums.
"""

from services.alerts import _parser
from services.alerts._parser import parse_context_alert

_LEVEL_NAMES = {"prh": "prior_rth_high", "prl": "prior_rth_low"}

_REAL_PAYLOADS = [
    "KDL|MES1!|prior_rth_high:7595.00|prior_rth_low:7530.00|prior_halfback:7562.50|tf:5",
    "KDL|MES1!|on_high:7590.00|on_low:7540.00|gap:12.5|gapfill:7548.25|gapdir:up|tf:5",
    "RVW|MNQ1!|rvw_d:29900.5|rvw_d_u1:29950.25|rvw_w:29880.0|rvw_w_u1:29990.0|tf:5",
]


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

    def test_the_payloads_the_deployed_indicators_actually_send(self):
        """Verbatim from key-daily-levels.pine:1216,1235 and rolling-vwap.pine:638."""
        for msg in _REAL_PAYLOADS:
            parsed = parse_context_alert(msg)
            assert parsed is not None
            assert parsed["chart_tf"] == "5", msg
            assert "tf" not in parsed["levels"], msg

    def test_a_string_valued_key_neither_warns_nor_mints_a_level(self, monkeypatch):
        """`event` is the guard's backstop entry — no indicator sends it since
        key-daily-levels.pine's gap_filled webhook was deleted. This pins the whole
        _STRING_VALUED_KEYS mechanism using the payload shape that exposed the bug.
        """
        warnings: list[str] = []
        monkeypatch.setattr(_parser, "log_warning", warnings.append)

        parse_context_alert("KDL|MES1!|prh:not_a_number")
        assert warnings, "control: a non-numeric price must still warn"
        warnings.clear()

        parsed = parse_context_alert("KDL|MES1!|event:gap_filled|gapdir:up|gapfill:7548.25|tf:5")
        assert parsed is not None
        assert parsed["chart_tf"] == "5"
        assert "event" not in parsed["levels"]
        assert warnings == []

    def test_a_fill_shaped_payload_cannot_mint_a_gap(self):
        """No `gap:` distance, so ContextAlertService's store_gap guard never fires.

        A gap is once-per-session state; nothing carrying only a fill price and a
        direction may ever look like a second gap.
        """
        parsed = parse_context_alert("KDL|MES1!|event:gap_filled|gapdir:up|gapfill:7548.25|tf:5")
        assert parsed is not None
        assert "distance" not in parsed["gap"]

    def test_a_bare_trailing_tf_token_leaves_chart_tf_unset(self):
        """What those three sites emitted before M2, and what every logged CSV still holds."""
        parsed = parse_context_alert("KDL|MES1!|on_high:7590.00|on_low:7540.00|5")
        assert parsed is not None
        assert "chart_tf" not in parsed
        assert sorted(parsed["levels"]) == ["on_high", "on_low"]
