"""
Tests for gap field extraction from KDL CSV rows.

The CSV carries the exact webhook payload, so gap, gapfill and gapdir arrive as
three key:value fields on one batched KDL line — one line yields at most one gap.
"""

from datetime import datetime
from decimal import Decimal

from constants.market import PT_TZ
from routers.alerts_backfill import _extract_gap_rows, parse_row_by_type


def _kdl(ts: str, ticker: str, fields: str) -> dict[str, str]:
    return {"Message": f"{ts},KDL|{ticker}|{fields}"}


class TestExtractGapRows:
    """Tests for _extract_gap_rows."""

    def test_extracts_complete_gap(self):
        """All 3 gap fields on the batched line → one gap record."""
        rows = [
            _kdl(
                "2026-01-22T06:35:00",
                "MES1!",
                "on_high:6080|on_low:5945|gap:25.5|gapfill:5970|gapdir:up",
            )
        ]
        gaps = _extract_gap_rows(rows)
        assert len(gaps) == 1
        gap = gaps[0]
        assert gap["ticker"] == "MES"
        assert gap["source"] == "KDL"
        assert gap["direction"] == "up"
        assert gap["distance"] == Decimal("25.5")
        assert gap["fill_price"] == Decimal("5970")
        assert gap["created_at"] == PT_TZ.localize(datetime(2026, 1, 22, 6, 35, 0))
        assert "gap:25.5" in gap["tv_alert_message"]
        assert "gapfill:5970" in gap["tv_alert_message"]
        assert "gapdir:up" in gap["tv_alert_message"]

    def test_gap_timestamp_is_comparable_with_level_timestamps(self):
        """Gap and level rows land in the same list; min()/max() must not raise.

        _extract_gap_rows used to leave its timestamps naive while parse_row_by_type
        localized to PT. Nothing caught it because the old per-level KDL CSV never
        emitted gap rows at all — once KDL logged its batched payload, the first
        gap row made every upload die on "can't compare offset-naive and
        offset-aware datetimes".
        """
        row = _kdl("2026-01-22T06:35:00", "MES1!", "on_high:6080|gap:25.5|gapfill:5970|gapdir:up")
        gap_rows = _extract_gap_rows([row])
        level_rows = parse_row_by_type(row, "levels")
        assert isinstance(level_rows, list)

        stamps = [r["created_at"] for r in gap_rows] + [r["created_at"] for r in level_rows]
        assert all(s.tzinfo is not None for s in stamps)
        assert min(stamps) == max(stamps)  # would raise TypeError on a mixed set

    def test_skips_incomplete_gap(self):
        """Missing one of the 3 fields → no gap record."""
        rows = [_kdl("2026-01-22T06:35:00", "MES1!", "on_high:6080|gap:25.5|gapfill:5970")]
        assert _extract_gap_rows(rows) == []

    def test_multiple_tickers(self):
        """Separate gap records per ticker."""
        rows = [
            _kdl("2026-01-22T06:35:00", "MES1!", "gap:25.5|gapfill:5970|gapdir:up"),
            _kdl("2026-01-22T06:35:00", "MNQ1!", "gap:100|gapfill:21500|gapdir:down"),
        ]
        gaps = _extract_gap_rows(rows)
        assert len(gaps) == 2
        assert {g["ticker"] for g in gaps} == {"MES", "MNQ"}

    def test_multiple_days(self):
        """Gap records for different timestamps are separate."""
        rows = [
            _kdl("2026-01-22T06:35:00", "MES1!", "gap:25.5|gapfill:5970|gapdir:up"),
            _kdl("2026-01-23T06:35:00", "MES1!", "gap:10|gapfill:6000|gapdir:down"),
        ]
        assert len(_extract_gap_rows(rows)) == 2

    def test_same_bar_emitted_once(self):
        """A repeated line for the same (timestamp, ticker) yields one gap, not two."""
        line = _kdl("2026-01-22T06:35:00", "MES1!", "gap:25.5|gapfill:5970|gapdir:up")
        assert len(_extract_gap_rows([line, dict(line)])) == 1

    def test_ignores_lines_without_gap_fields(self):
        """A KDL line carrying only levels produces no gap."""
        rows = [_kdl("2026-01-22T06:35:00", "MES1!", "on_high:6080|on_low:5945")]
        assert _extract_gap_rows(rows) == []

    def test_ignores_non_kdl_sources(self):
        """Gap field names from non-KDL sources are ignored."""
        rows = [{"Message": "2026-01-22T06:35:00,MA|MES1!|D8EMA|6048.75"}]
        assert _extract_gap_rows(rows) == []

    def test_empty_rows(self):
        """No rows → no gaps."""
        assert _extract_gap_rows([]) == []

    def test_malformed_rows_skipped(self):
        """Rows with bad format are silently skipped."""
        rows = [
            {"Message": ""},
            {"Message": "not-a-timestamp,KDL|MES1!|gap:25.5|gapfill:5970|gapdir:up"},
            {"Message": "2026-01-22T06:35:00,too-few"},
        ]
        assert _extract_gap_rows(rows) == []

    def test_down_gap(self):
        """Down gap direction is captured correctly."""
        rows = [_kdl("2026-01-22T06:35:00", "MES1!", "gap:15.75|gapfill:6020|gapdir:down")]
        gaps = _extract_gap_rows(rows)
        assert len(gaps) == 1
        assert gaps[0]["direction"] == "down"
        assert gaps[0]["fill_price"] == Decimal("6020")


class TestBatchedLevelParsing:
    """A batched KDL line fans out into one level row per key:value pair."""

    def test_batched_line_yields_all_levels(self):
        result = parse_row_by_type(
            _kdl("2026-01-22T06:35:00", "MES1!", "on_high:6080|on_low:5945"), "levels"
        )
        assert isinstance(result, list)
        by_name = {r["name"]: r for r in result}
        assert set(by_name) == {"on_high", "on_low"}
        assert by_name["on_high"]["price"] == Decimal("6080")
        assert by_name["on_high"]["ticker"] == "MES"
        assert by_name["on_high"]["source"] == "KDL"

    def test_gap_and_gapdir_are_not_levels(self):
        """gap/gapdir route to gap metadata; gap_fill IS a level, as live stores it."""
        result = parse_row_by_type(
            _kdl("2026-01-22T06:35:00", "MES1!", "on_high:6080|gap:25.5|gapfill:5970|gapdir:up"),
            "levels",
        )
        assert isinstance(result, list)
        names = {r["name"] for r in result}
        assert "gap" not in names
        assert "gapdir" not in names
        assert names == {"on_high", "gap_fill"}

    def test_trailing_chart_tf_is_inert(self):
        """The bare TF token has no colon, so it never becomes a phantom level."""
        result = parse_row_by_type(_kdl("2026-01-22T06:35:00", "MES1!", "on_high:6080|5"), "levels")
        assert isinstance(result, list)
        assert {r["name"] for r in result} == {"on_high"}
