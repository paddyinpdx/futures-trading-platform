"""
Tests for gap field extraction from KDL CSV rows.

Tests the _extract_gap_rows function and gap field skipping in parse_row_by_type.
"""

from datetime import datetime
from decimal import Decimal

from routers.alerts_backfill import _extract_gap_rows, parse_row_by_type


class TestExtractGapRows:
    """Tests for _extract_gap_rows."""

    def test_extracts_complete_gap(self):
        """All 3 gap fields for same timestamp+ticker → one gap record."""
        rows = [
            {"Message": "2026-01-22T06:35:00,KDL|MES1!|gap|25.5"},
            {"Message": "2026-01-22T06:35:00,KDL|MES1!|gapfill|5970"},
            {"Message": "2026-01-22T06:35:00,KDL|MES1!|gapdir|up"},
        ]
        gaps = _extract_gap_rows(rows)
        assert len(gaps) == 1
        gap = gaps[0]
        assert gap["ticker"] == "MES"
        assert gap["source"] == "KDL"
        assert gap["direction"] == "up"
        assert gap["distance"] == Decimal("25.5")
        assert gap["fill_price"] == Decimal("5970")
        assert gap["created_at"] == datetime(2026, 1, 22, 6, 35, 0)
        assert "gap:25.5" in gap["tv_alert_message"]
        assert "gapfill:5970" in gap["tv_alert_message"]
        assert "gapdir:up" in gap["tv_alert_message"]

    def test_skips_incomplete_gap(self):
        """Missing one of the 3 fields → no gap record."""
        rows = [
            {"Message": "2026-01-22T06:35:00,KDL|MES1!|gap|25.5"},
            {"Message": "2026-01-22T06:35:00,KDL|MES1!|gapfill|5970"},
            # Missing gapdir
        ]
        gaps = _extract_gap_rows(rows)
        assert len(gaps) == 0

    def test_multiple_tickers(self):
        """Separate gap records per ticker."""
        rows = [
            {"Message": "2026-01-22T06:35:00,KDL|MES1!|gap|25.5"},
            {"Message": "2026-01-22T06:35:00,KDL|MES1!|gapfill|5970"},
            {"Message": "2026-01-22T06:35:00,KDL|MES1!|gapdir|up"},
            {"Message": "2026-01-22T06:35:00,KDL|MNQ1!|gap|100"},
            {"Message": "2026-01-22T06:35:00,KDL|MNQ1!|gapfill|21500"},
            {"Message": "2026-01-22T06:35:00,KDL|MNQ1!|gapdir|down"},
        ]
        gaps = _extract_gap_rows(rows)
        assert len(gaps) == 2
        tickers = {g["ticker"] for g in gaps}
        assert tickers == {"MES", "MNQ"}

    def test_multiple_days(self):
        """Gap records for different timestamps are separate."""
        rows = [
            {"Message": "2026-01-22T06:35:00,KDL|MES1!|gap|25.5"},
            {"Message": "2026-01-22T06:35:00,KDL|MES1!|gapfill|5970"},
            {"Message": "2026-01-22T06:35:00,KDL|MES1!|gapdir|up"},
            {"Message": "2026-01-23T06:35:00,KDL|MES1!|gap|10"},
            {"Message": "2026-01-23T06:35:00,KDL|MES1!|gapfill|6000"},
            {"Message": "2026-01-23T06:35:00,KDL|MES1!|gapdir|down"},
        ]
        gaps = _extract_gap_rows(rows)
        assert len(gaps) == 2

    def test_ignores_non_gap_fields(self):
        """Normal KDL level rows are ignored."""
        rows = [
            {"Message": "2026-01-22T06:35:00,KDL|MES1!|on_high|6080"},
            {"Message": "2026-01-22T06:35:00,KDL|MES1!|on_low|5945"},
        ]
        gaps = _extract_gap_rows(rows)
        assert len(gaps) == 0

    def test_ignores_non_kdl_sources(self):
        """Gap field names from non-KDL sources are ignored."""
        rows = [
            {"Message": "2026-01-22T06:35:00,MA|MES1!|gap|25.5"},
            {"Message": "2026-01-22T06:35:00,MA|MES1!|gapfill|5970"},
            {"Message": "2026-01-22T06:35:00,MA|MES1!|gapdir|up"},
        ]
        gaps = _extract_gap_rows(rows)
        assert len(gaps) == 0

    def test_empty_rows(self):
        """No rows → no gaps."""
        assert _extract_gap_rows([]) == []

    def test_malformed_rows_skipped(self):
        """Rows with bad format are silently skipped."""
        rows = [
            {"Message": ""},
            {"Message": "not-a-timestamp,KDL|MES1!|gap|25.5"},
            {"Message": "2026-01-22T06:35:00,too|few"},
        ]
        gaps = _extract_gap_rows(rows)
        assert len(gaps) == 0

    def test_down_gap(self):
        """Down gap direction is captured correctly."""
        rows = [
            {"Message": "2026-01-22T06:35:00,KDL|MES1!|gap|15.75"},
            {"Message": "2026-01-22T06:35:00,KDL|MES1!|gapfill|6020"},
            {"Message": "2026-01-22T06:35:00,KDL|MES1!|gapdir|down"},
        ]
        gaps = _extract_gap_rows(rows)
        assert len(gaps) == 1
        assert gaps[0]["direction"] == "down"
        assert gaps[0]["fill_price"] == Decimal("6020")


class TestGapFieldSkipping:
    """Tests that gap fields are skipped in the level parser."""

    def test_gap_field_returns_none(self):
        """Gap distance field should return None, not be stored as a level."""
        result = parse_row_by_type({"Message": "2026-01-22T06:35:00,KDL|MES1!|gap|25.5"}, "levels")
        assert result is None

    def test_gapfill_field_returns_none(self):
        """Gap fill price field should return None."""
        result = parse_row_by_type(
            {"Message": "2026-01-22T06:35:00,KDL|MES1!|gapfill|5970"}, "levels"
        )
        assert result is None

    def test_gapdir_field_returns_none(self):
        """Gap direction field should return None (previously threw ValueError)."""
        result = parse_row_by_type({"Message": "2026-01-22T06:35:00,KDL|MES1!|gapdir|up"}, "levels")
        assert result is None

    def test_normal_level_still_parses(self):
        """Non-gap KDL fields still parse normally."""
        result = parse_row_by_type(
            {"Message": "2026-01-22T06:35:00,KDL|MES1!|on_high|6080"}, "levels"
        )
        assert result is not None
        assert result["name"] == "on_high"
        assert result["price"] == Decimal("6080")
