"""FVG* metadata surfacing in the backtest Excel export.

Covers the two pure helpers that feed the Trades sheet's metadata columns and
the headline WR-by-flag rows. No DB — these operate on already-fetched rows.
"""

from __future__ import annotations

import json

from services.backtest_export import (
    _FVG_META_HEADERS,
    _fvg_flag_wr_rows,
    _fvg_meta_values,
)


class TestFvgMetaValues:
    def test_extracts_fields_and_derives_zone_size(self):
        meta = {
            "was_ec": True,
            "gated": False,
            "gate_reason": None,
            "zone_low": 100.0,
            "zone_high": 118.5,
            "confirm_rel_vol": 1.5,
            "slope_deg": -20.0,
            "zone_age_min": 65,
        }
        d = dict(zip(_FVG_META_HEADERS, _fvg_meta_values(meta), strict=True))
        assert d["was_ec"] is True
        assert d["gated"] is False
        assert d["gate_reason"] == ""  # None → blank cell, not the string "None"
        assert d["zone_size"] == 18.5  # 118.5 − 100.0
        assert d["confirm_rel_vol"] == 1.5
        assert d["b1_body_ratio"] == ""  # absent FVGCBO key → blank

    def test_none_metadata_is_all_blank(self):
        assert _fvg_meta_values(None) == [""] * len(_FVG_META_HEADERS)

    def test_missing_zone_bound_blanks_zone_size(self):
        d = dict(zip(_FVG_META_HEADERS, _fvg_meta_values({"zone_high": 50}), strict=True))
        assert d["zone_size"] == ""

    def test_handles_jsonb_string(self):
        """asyncpg returns JSONB as a string; the helper must parse it."""
        raw = json.dumps({"was_ec": False, "zone_low": 10, "zone_high": 25})
        d = dict(zip(_FVG_META_HEADERS, _fvg_meta_values(raw), strict=True))
        assert d["was_ec"] is False
        assert d["zone_size"] == 15


class TestFvgFlagWrRows:
    def test_computes_win_rate_per_flag_bucket(self):
        trades = [
            {"alert_metadata": {"was_ec": True}, "pnl_points": 10},
            {"alert_metadata": {"was_ec": True}, "pnl_points": -5},
            {"alert_metadata": {"was_ec": False}, "pnl_points": 8},
            {"alert_metadata": {"gated": True}, "pnl_points": -3},
        ]
        by_label = {label.split(" (")[0]: wr for label, wr, _ in _fvg_flag_wr_rows(trades)}
        assert by_label["WR was_ec=True"] == 0.5  # 1 win of 2
        assert by_label["WR was_ec=False"] == 1.0  # 1 win of 1
        assert by_label["WR gated=True"] == 0.0  # 0 win of 1

    def test_label_carries_sample_size_and_pct_format(self):
        trades = [{"alert_metadata": {"was_ec": True}, "pnl_points": 1}]
        rows = _fvg_flag_wr_rows(trades)
        assert rows == [("WR was_ec=True (n=1)", 1.0, "0.0%")]

    def test_trades_without_fvg_metadata_produce_no_rows(self):
        trades = [{"alert_metadata": None, "pnl_points": 5}]
        assert _fvg_flag_wr_rows(trades) == []


class TestConfigSheetEffectiveMerge:
    def _render(self, config):
        from openpyxl import Workbook

        from services.backtest_export import _build_config_sheet

        ws = Workbook().active
        _build_config_sheet(ws, config)
        rows = {}
        marks = {}
        for r in range(2, ws.max_row + 1):
            k = ws.cell(row=r, column=1).value
            if k is None:
                continue
            rows[str(k)] = ws.cell(row=r, column=2).value
            marks[str(k)] = ws.cell(row=r, column=3).value
        return rows, marks

    def test_override_is_merged_once_and_marked(self):
        rows, marks = self._render(
            {
                "management": {"disallow_gated_trade_alerts": True, "daily_loss_limit": 1500},
                "_settings_override": {"management": {"disallow_gated_trade_alerts": False}},
            }
        )
        # Effective (overridden) value wins, shown once in the management block.
        assert rows["management.disallow_gated_trade_alerts"] == "False"
        assert marks["management.disallow_gated_trade_alerts"] == "✓ run override"
        # Untouched setting carries through unmarked.
        assert rows["management.daily_loss_limit"] == "1500"
        assert marks["management.daily_loss_limit"] in (None, "")
        # The raw _settings_override.* subtree is no longer dumped separately.
        assert not any(k.startswith("_settings_override") for k in rows)

    def test_no_override_renders_base_plainly(self):
        rows, marks = self._render({"management": {"daily_loss_limit": 1500}})
        assert rows["management.daily_loss_limit"] == "1500"
        assert marks["management.daily_loss_limit"] in (None, "")
