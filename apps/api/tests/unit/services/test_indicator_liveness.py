"""Unit tests for any-alert indicator liveness (Alerts Data health widget).

Covers the source→indicator registry, chart-TF normalization, the FVGNEW/
FVGFILL chart-TF extraction, and the TF-gated liveness recorder. No DB — the
heartbeat repo is mocked.
"""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from constants.indicators import (
    EXPECTED_INDICATORS,
    INDICATOR_REGISTRY,
    SOURCE_TO_INDICATOR,
    normalize_chart_tf,
)
from handlers.alerts import _chart_tf_from_meta, _record_indicator_liveness
from services.alerts._parser import parse_context_alert


class TestNormalizeChartTf:
    def test_label_forms_map_to_period(self):
        assert normalize_chart_tf("1m") == "1"
        assert normalize_chart_tf("5m") == "5"
        assert normalize_chart_tf("1H") == "60"
        assert normalize_chart_tf("4H") == "240"

    def test_period_forms_pass_through(self):
        assert normalize_chart_tf("1") == "1"
        assert normalize_chart_tf("5") == "5"
        assert normalize_chart_tf("60") == "60"

    def test_empty_and_none(self):
        assert normalize_chart_tf(None) is None
        assert normalize_chart_tf("") is None
        assert normalize_chart_tf("  ") is None

    def test_whitespace_trimmed(self):
        assert normalize_chart_tf(" 1m ") == "1"


class TestRegistryConsistency:
    def test_every_mapped_indicator_is_registered(self):
        for source, indicator in SOURCE_TO_INDICATOR.items():
            assert indicator in INDICATOR_REGISTRY, (
                f"{source}→{indicator} but {indicator} not in EXPECTED_INDICATORS"
            )

    def test_every_displayed_indicator_has_at_least_one_source(self):
        mapped = set(SOURCE_TO_INDICATOR.values())
        for name, _ticker, _tf, _fire in EXPECTED_INDICATORS:
            assert name in mapped, f"{name} has no source in SOURCE_TO_INDICATOR"


class TestFvgChartTfExtraction:
    def test_fvgnew_real_payload_extracts_chart_tf(self):
        # Deployed shape: FVGNEW|tvid|ticker|zone|top|bottom|htf|chartTf|runStart
        msg = "FVGNEW|164800|MNQ1!|demand|30527.5|30486|1H|1m|2026-05-30T09:49:04"
        result = parse_context_alert(msg)
        assert result is not None
        assert result["source"] == "FVGNEW"
        assert result.get("chart_tf") == "1m"

    def test_fvgfill_extracts_chart_tf(self):
        msg = "FVGFILL|164800|MNQ1!|demand|30527.5|30486|1H|1m|2026-05-30T09:49:04"
        result = parse_context_alert(msg)
        assert result is not None
        assert result["source"] == "FVGFILL"
        assert result.get("chart_tf") == "1m"

    def test_legacy_fvgnew_without_tf_has_no_chart_tf(self):
        result = parse_context_alert("FVGNEW|MES!|demand|6045|6040")
        assert result is not None
        assert "chart_tf" not in result

    def test_fvgnew_raw_period_form_extracts_chart_tf(self):
        # Post-standardization: indicators emit bare timeframe.period ("1"),
        # not the "1m" label. The TF regex must accept it or chart_tf is dropped.
        msg = "FVGNEW|164800|MNQ1!|demand|30527.5|30486|60|1|2026-05-30T09:49:04"
        result = parse_context_alert(msg)
        assert result is not None
        assert result.get("chart_tf") == "1"


class TestChartTfFromMeta:
    def test_top_level_chart_tf(self):
        assert _chart_tf_from_meta({"chart_tf": "1", "zone_low": 30112.5}) == "1"

    def test_nested_htf_mean_reversion_chart_tf(self):
        # LRCTAG/HTFPVTSWP confirmed reversals nest the whole payload one level
        # deeper — the regression that left PB_LRC / PB_PIVOT_REVERSAL stale.
        meta = {"htf_mean_reversion": {"chart_tf": "1", "origin_source": "LRCTAG"}}
        assert _chart_tf_from_meta(meta) == "1"

    def test_top_level_wins_over_nested(self):
        meta = {"chart_tf": "5", "htf_mean_reversion": {"chart_tf": "1"}}
        assert _chart_tf_from_meta(meta) == "5"

    def test_missing_everywhere(self):
        assert _chart_tf_from_meta({"zone_low": 30112.5}) is None
        assert _chart_tf_from_meta({"htf_mean_reversion": {"side": "lower"}}) is None

    def test_non_dict_inputs(self):
        assert _chart_tf_from_meta(None) is None
        assert _chart_tf_from_meta("1") is None
        assert _chart_tf_from_meta({"htf_mean_reversion": "not-a-dict"}) is None


class TestRecordIndicatorLiveness:
    SEEN = datetime(2026, 5, 31, 13, 1, 0, tzinfo=timezone.utc)

    def _patched_repo(self):
        repo_instance = MagicMock()
        repo_instance.record = AsyncMock()
        repo_cls = MagicMock(return_value=repo_instance)
        return repo_cls, repo_instance

    async def _run(self, source, ticker, chart_tf):
        repo_cls, repo_instance = self._patched_repo()
        with patch(
            "repositories.indicator_heartbeats.IndicatorHeartbeatsRepository",
            repo_cls,
        ):
            await _record_indicator_liveness(
                db_pool=MagicMock(),
                source=source,
                ticker=ticker,
                chart_tf_raw=chart_tf,
                seen_at=self.SEEN,
            )
        return repo_instance.record

    async def test_matching_tf_records_for_correct_indicator(self):
        record = await self._run("FVGNEW", "MNQ", "1m")
        record.assert_awaited_once()
        kwargs = record.await_args.kwargs
        assert kwargs["indicator_name"] == "PB_FVG"
        assert kwargs["ticker"] == "MNQ"
        assert kwargs["timeframe"] == "1"  # normalized

    async def test_period_form_also_matches(self):
        record = await self._run("FVGREV", "MNQ", "1")
        record.assert_awaited_once()

    async def test_wrong_tf_does_not_record(self):
        record = await self._run("FVGNEW", "MNQ", "5m")  # FVG registered on 1m
        record.assert_not_awaited()

    async def test_missing_tf_does_not_record(self):
        record = await self._run("FVGNEW", "MNQ", None)
        record.assert_not_awaited()

    async def test_wrong_ticker_does_not_record(self):
        record = await self._run("FVGNEW", "ES", "1m")
        record.assert_not_awaited()

    async def test_unmapped_source_does_not_record(self):
        record = await self._run("KDL", "MNQ", "5m")  # Levels-Data, not in map
        record.assert_not_awaited()

    async def test_heartbeat_source_ignored_here(self):
        record = await self._run("HEARTBEAT", "MNQ", "1")
        record.assert_not_awaited()

    async def test_none_source_does_not_record(self):
        record = await self._run(None, "MNQ", "1")
        record.assert_not_awaited()
