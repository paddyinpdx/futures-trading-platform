"""Unit tests for the confirmed reversal payloads (LRCTAG / HTFPVTSWP `rev`).

These are the trade-opening payloads the indicators emit after confirming a
reversal in-Pine (EMA-2/2). They share a leading shape and are discriminated
from the raw tag/sweep by the `rev` literal at p[3]:

    <SRC>|<tvid>|<ticker>|<dir>|<entry>|rev|<extreme>|<near>|<far>|<ts>|...
        LRCTAG tail:    |<slope_dir>|<side>|<htf>|<chartTf>|<runStartIso>
        HTFPVTSWP tail: |<sweptPrice>|<htf>|<chartTf>|<runStartIso>

The geometry rides on `metadata.htf_mean_reversion`; Keryx resolves SL/TP downstream.
"""

import pytest

pydantic = pytest.importorskip("pydantic", reason="pydantic required")

from services.alerts._parser import is_context_alert, parse_trade_alert


class TestLRCTAGConfirmed:
    def test_bearish_with_tvid(self):
        msg = (
            "LRCTAG|123456|MNQ1!|bearish|30100.0|rev|30150.0|30090.0|30160.0|"
            "2026-06-01T11:05:00Z|bull|upper|1H|1|2026-06-01T00:00:00Z"
        )
        r = parse_trade_alert(msg)

        assert r["source"] == "LRCTAG"
        assert r["ticker"] == "MNQ"
        assert r["direction"] == "bearish"
        assert r["pattern_type"] == "reversal"
        assert r["price"] == 30100.0
        assert r["alert_tvid"] == "123456"

        htfmr = r["metadata"]["htf_mean_reversion"]
        assert htfmr["origin_source"] == "LRCTAG"
        assert htfmr["confirmed_reversal"] is True
        assert htfmr["alert_price"] == 30100.0
        assert htfmr["extreme"] == 30150.0
        # Short: near edge below entry (entry side), far edge above (deep test).
        assert htfmr["near_edge"] == 30090.0
        assert htfmr["far_edge"] == 30160.0
        assert htfmr["confirm_time"] == "2026-06-01T11:05:00Z"
        assert htfmr["slope_dir"] == "bull"
        assert htfmr["side"] == "upper"
        assert htfmr["chart_tf"] == "1"
        assert htfmr["tvid"] == "123456"

    def test_bullish_without_tvid(self):
        msg = (
            "LRCTAG|MNQ1!|bullish|30100.0|rev|30050.0|30110.0|30040.0|"
            "2026-06-01T11:05:00Z|bear|lower|1H|1|2026-06-01T00:00:00Z"
        )
        r = parse_trade_alert(msg)

        assert r["direction"] == "bullish"
        assert "alert_tvid" not in r
        htfmr = r["metadata"]["htf_mean_reversion"]
        assert "tvid" not in htfmr
        # Long: near edge above entry, far edge below.
        assert htfmr["near_edge"] == 30110.0
        assert htfmr["far_edge"] == 30040.0
        assert htfmr["side"] == "lower"
        assert htfmr["slope_dir"] == "bear"

    def test_raw_tag_still_parses(self):
        """A raw LRCTAG tag (side at p[3], not `rev`) keeps the legacy shape
        and carries no htf_mean_reversion geometry."""
        msg = "LRCTAG|MNQ1!|bearish|30448.26|upper|1.5|60|30400|bull|0.5|30420|30|30460|30380"
        r = parse_trade_alert(msg)

        assert r["source"] == "LRCTAG"
        assert r["direction"] == "bearish"
        assert "htf_mean_reversion" not in (r.get("metadata") or {})
        assert r["metadata"]["side"] == "upper"


class TestHTFPVTSWPConfirmed:
    def test_bullish_with_tvid(self):
        msg = (
            "HTFPVTSWP|654321|MNQ1!|bullish|29800.0|rev|29750.0|29810.0|29740.0|"
            "2026-06-01T07:00:00Z|29760.0|1H|1|2026-06-01T00:00:00Z"
        )
        r = parse_trade_alert(msg)

        assert r["source"] == "HTFPVTSWP"
        assert r["ticker"] == "MNQ"
        assert r["direction"] == "bullish"
        assert r["price"] == 29800.0
        assert r["alert_tvid"] == "654321"

        htfmr = r["metadata"]["htf_mean_reversion"]
        assert htfmr["origin_source"] == "HTFPVTSWP"
        assert htfmr["confirmed_reversal"] is True
        assert htfmr["alert_price"] == 29800.0
        assert htfmr["extreme"] == 29750.0
        # Long: near edge above entry, far edge below.
        assert htfmr["near_edge"] == 29810.0
        assert htfmr["far_edge"] == 29740.0
        assert htfmr["swept_price"] == 29760.0
        assert htfmr["side"] == "lower"
        assert htfmr["chart_tf"] == "1"
        assert htfmr["tvid"] == "654321"
        # HTFPVTSWP carries no slope_dir.
        assert "slope_dir" not in htfmr

    def test_bearish_side_mapping(self):
        msg = (
            "HTFPVTSWP|MNQ1!|bearish|29800.0|rev|29850.0|29790.0|29860.0|"
            "2026-06-01T07:00:00Z|29840.0|1H|1|2026-06-01T00:00:00Z"
        )
        r = parse_trade_alert(msg)
        htfmr = r["metadata"]["htf_mean_reversion"]
        assert htfmr["side"] == "upper"
        # Short: near below entry, far above.
        assert htfmr["near_edge"] == 29790.0
        assert htfmr["far_edge"] == 29860.0

    def test_raw_sweep_still_parses(self):
        """A raw HTFPVTSWP sweep (HTF label at p[3]) keeps the legacy shape."""
        msg = "HTFPVTSWP|123456|MNQ1!|bullish|29812.0|1H"
        r = parse_trade_alert(msg)

        assert r["source"] == "HTFPVTSWP"
        assert r["direction"] == "bullish"
        assert r["price"] == 29812.0
        assert "htf_mean_reversion" not in (r.get("metadata") or {})
        assert r["metadata"]["chart_tf"] == "1H"


def test_confirmed_sources_route_as_trade_alerts():
    """Confirmed reversals must not be misrouted as context alerts."""
    assert is_context_alert("LRCTAG|123456|MNQ1!|bearish|30100.0|rev|x") is False
    assert is_context_alert("HTFPVTSWP|123456|MNQ1!|bullish|29800.0|rev|x") is False
