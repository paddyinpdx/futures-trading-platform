"""
Backtest Excel Export Service

Generates .xlsx workbooks from completed backtest runs for deep post-hoc analysis.
Uses openpyxl to create multi-sheet workbooks with formatted data.
"""

import json
from collections.abc import Mapping
from datetime import tzinfo
from io import BytesIO
from uuid import UUID

import asyncpg
import pytz
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from constants.market import TIMEZONE_PT
from domain.types import (
    BacktestRunRow,
    JsonValue,
    QualificationExportRow,
    TradeExitRow,
    TradeRowWithContext,
)
from services.backtest_anomaly import AnomalyReport
from utils.instruments import get_contract_multiplier, get_trade_pnl_dollars


# Shared styles
_SZ = 14
_PRICE_FMT = "#,##0.00"
_CURRENCY_FMT = "$#,##0.00"
_DATETIME_FMT = "M/D/YY h:mm AM/PM"
_DEFAULT_FONT = Font(size=_SZ)
_BOLD = Font(bold=True, size=_SZ)
_GREEN_FILL = PatternFill(start_color="E2EFDA", end_color="E2EFDA", fill_type="solid")
_RED_FILL = PatternFill(start_color="FCE4EC", end_color="FCE4EC", fill_type="solid")
_ANOMALY_FILL = PatternFill(start_color="F4CCCC", end_color="F4CCCC", fill_type="solid")
_GREEN_FONT = Font(color="2E7D32", size=_SZ)
_RED_FONT = Font(color="C62828", size=_SZ)


# Exit reason color map — consistent across all charts
_EXIT_COLORS: dict[str, str] = {
    "stop_loss": "C62828",
    "daily_loss_circuit_breaker": "B71C1C",
    "tighten_on_in_profit": "E65100",
    "tighten_on_tp": "E65100",
    "tp:fallback": "2E7D32",
    "tp:mac_1m200sma_exit": "43A047",
    "tp:other": "81C784",
    "rev_direction_change": "1565C0",
    "mac_direction_change": "42A5F5",
    "pre_on_flat": "455A64",
    "friday_flat": "37474F",
    "max_contracts_reached": "78909C",
}
# Green shades for dynamic top-5 TP levels
_TP_COLORS = ["1B5E20", "33691E", "558B2F", "689F38", "7CB342"]
_EXIT_COLOR_DEFAULT = "9E9E9E"


def _color_exit_series(
    chart: object, reasons: list[str], color_map: dict[str, str] | None = None
) -> None:
    """Apply consistent colors to chart series based on exit reason names."""
    colors = color_map or _EXIT_COLORS
    for i, series in enumerate(chart.series):  # type: ignore[attr-defined]
        reason = reasons[i] if i < len(reasons) else ""
        series.graphicalProperties.solidFill = colors.get(reason, _EXIT_COLOR_DEFAULT)


def _widen_chart_col(ws: Worksheet, col: str = "A", width: float = 140) -> None:
    """Set a column width on chart sheets (Excel width units)."""
    ws.column_dimensions[col].width = width


def _num(val: JsonValue, default: float = 0) -> float:
    """Extract a numeric value from a JsonValue, returning default if not numeric."""
    if isinstance(val, (int, float)):
        return float(val)
    return default


def _write_dt(ws: Worksheet, row: int, col: int, dt_val: object, tz: tzinfo) -> None:
    """Write a datetime value as a naive PT datetime with date-time formatting."""
    if dt_val is None:
        ws.cell(row=row, column=col, value="")
        return
    from datetime import datetime as dt_cls

    if isinstance(dt_val, dt_cls):
        # Convert to PT and strip tzinfo (Excel doesn't support tz-aware datetimes)
        local = dt_val.astimezone(tz)
        cell = ws.cell(row=row, column=col, value=local.replace(tzinfo=None))
        cell.number_format = _DATETIME_FMT
    elif isinstance(dt_val, str) and dt_val:
        try:
            parsed = dt_cls.fromisoformat(dt_val)
            local = parsed.astimezone(tz)
            cell = ws.cell(row=row, column=col, value=local.replace(tzinfo=None))
            cell.number_format = _DATETIME_FMT
        except (ValueError, TypeError):
            ws.cell(row=row, column=col, value=dt_val)
    else:
        ws.cell(row=row, column=col, value="")


async def generate_backtest_export(
    run_id: UUID,
    db_pool: asyncpg.Pool,
) -> tuple[BytesIO, str, int]:
    """Generate an Excel workbook from a completed backtest run.

    Queries all data from DB (runs after backtest is complete and flushed).

    Args:
        run_id: Backtest run UUID
        db_pool: Database connection pool

    Returns:
        Tuple of (BytesIO buffer, suggested filename)
    """
    from repositories.alerts import AlertRepository
    from repositories.backtest_runs import BacktestRunRepository
    from repositories.trades import CLOSED_STATUSES, TradeRepository

    run_repo = BacktestRunRepository(db_pool)
    trade_repo = TradeRepository(db_pool)
    alert_repo = AlertRepository(db_pool)

    # Fetch run metadata
    run = await run_repo.get_by_id(run_id)
    if not run:
        raise ValueError(f"Backtest run {run_id} not found")

    date_start = run.get("date_range_start")
    date_end = run.get("date_range_end")
    ticker = run.get("ticker", "")

    # Fetch trades
    all_trades = await trade_repo.get_trades_by_run(CLOSED_STATUSES, run_id)
    all_trade_ids = [t["id"] for t in all_trades]
    exits_by_trade = await trade_repo.get_exits_for_trades(all_trade_ids)

    # Fetch qualifications
    qualifications = await alert_repo.get_qualifications_for_run(run_id)

    # Parse summary from stored JSONB
    raw_summary = run.get("summary")
    summary: dict[str, JsonValue] = {}
    if isinstance(raw_summary, dict):
        summary = dict(raw_summary)
    elif isinstance(raw_summary, str):
        summary = json.loads(raw_summary)

    pt = pytz.timezone(TIMEZONE_PT)
    multiplier = get_contract_multiplier(ticker)

    # Build workbook
    wb = Workbook()

    # Set default font size for all sheets
    wb._named_styles["Normal"].font = _DEFAULT_FONT

    # --- Sheet 1: Daily Summary ---
    ws_daily = wb.active
    assert ws_daily is not None
    ws_daily.title = "Daily Summary"
    _build_daily_sheet(ws_daily, summary, run)

    # --- Sheet 3: Alert Qualifications ---
    ws_quals = wb.create_sheet("Alert Qualifications")
    _build_qualifications_sheet(ws_quals, qualifications, pt)

    # --- Sheet 3b: Alert Qual Charts (separate sheet so filtering doesn't affect charts) ---
    _CHART_TAB_COLOR = "1A237E"  # dark blue

    ws_qual_charts = wb.create_sheet("Trade Qualification Result")
    ws_qual_charts.sheet_properties.tabColor = _CHART_TAB_COLOR
    _build_qualifications_charts(ws_qual_charts, qualifications)

    # --- Anomaly detection ---
    from services.backtest_anomaly import detect_anomalies

    anomaly_report = detect_anomalies(all_trades, exits_by_trade)

    # --- Sheet 4: Trades ---
    ws_trades = wb.create_sheet("Trades")
    _build_trades_sheet(
        ws_trades, all_trades, exits_by_trade, pt, multiplier, summary, anomaly_report
    )

    # --- Sheet 4b: Trade Charts ---
    ws_trade_charts = wb.create_sheet("Trade Charts")
    ws_trade_charts.sheet_properties.tabColor = _CHART_TAB_COLOR
    _build_trades_charts(ws_trade_charts, all_trades, exits_by_trade, pt)

    # --- Sheet 5: Trade Exits (partial closes) ---
    ws_exits = wb.create_sheet("Trade Exits")
    _build_exits_sheet(ws_exits, all_trades, exits_by_trade, pt, multiplier)

    # --- Sheet 5b: Trade Exit Charts ---
    ws_exit_charts = wb.create_sheet("Exit Charts")
    ws_exit_charts.sheet_properties.tabColor = _CHART_TAB_COLOR
    _build_exits_charts(ws_exit_charts, all_trades, exits_by_trade)

    # --- Sheet 6: Config Snapshot ---
    config_snapshot = run.get("config_snapshot")
    if isinstance(config_snapshot, str):
        config_snapshot = json.loads(config_snapshot)
    if isinstance(config_snapshot, dict):
        ws_config = wb.create_sheet("Config")
        _build_config_sheet(ws_config, config_snapshot)

    # --- Sheet 7: Data Availability ---
    data_availability = run.get("data_availability")
    if isinstance(data_availability, str):
        data_availability = json.loads(data_availability)
    if isinstance(data_availability, dict):
        ws_da = wb.create_sheet("Data Availability")
        _build_data_availability_sheet(ws_da, data_availability)

    # Save to buffer
    buffer = BytesIO()
    wb.save(buffer)
    buffer.seek(0)

    # Build filename
    short_id = str(run_id)[:8]
    total_pts = round(_num(summary.get("total_points", 0))) if summary else 0
    pts_str = f"+{total_pts}" if total_pts >= 0 else str(total_pts)
    total_pnl = round(_num(summary.get("total_pnl_dollars", 0))) if summary else 0
    pnl_str = f"+${total_pnl}" if total_pnl >= 0 else f"-${abs(total_pnl)}"
    filename = f"backtest_{short_id}_{date_start}_{date_end}_{pts_str}pts_{pnl_str}.xlsx"

    return buffer, filename, anomaly_report.total_count


def _get_trade_source(trade: TradeRowWithContext) -> str:
    """Display source for a trade."""
    src = trade.get("alert_source") or ("Manual" if trade.get("manual") else "Unknown")
    return str(src)


# FVG* trailing-JSON fields surfaced as Trades-sheet columns (after Anomalies),
# so win rate can be sliced by any of them via the sheet's autofilter.
_FVG_META_HEADERS = [
    "was_ec",
    "gated",
    "gate_reason",
    "zone_size",
    "confirm_rel_vol",
    "slope_deg",
    "zone_age_min",
    "b1_body_ratio",
    "break_atr",
    "brk_rel_vol",
]


def _fvg_meta_values(metadata: JsonValue) -> list[object]:
    """Ordered values for _FVG_META_HEADERS. Missing keys → "" (blank cell).
    zone_size is derived from zone_high − zone_low."""
    from utils.transformers import safe_jsonb

    m = safe_jsonb(metadata) or {}
    zlow, zhigh = m.get("zone_low"), m.get("zone_high")
    zsize: object = (
        round(float(zhigh) - float(zlow), 1)
        if isinstance(zlow, (int, float)) and isinstance(zhigh, (int, float))
        else ""
    )

    def g(k: str) -> object:
        v = m.get(k)
        return "" if v is None else v

    return [
        g("was_ec"),
        g("gated"),
        g("gate_reason"),
        zsize,
        g("confirm_rel_vol"),
        g("slope_deg"),
        g("zone_age_min"),
        g("b1_body_ratio"),
        g("break_atr"),
        g("brk_rel_vol"),
    ]


def _fvg_flag_wr_rows(trades: list[TradeRowWithContext]) -> list[tuple[str, float, str]]:
    """(label, win_rate_fraction, fmt) rows for boolean FVG* flags — surfaced in the
    headline stats block so 'WR by was_ec / gated' needs no pivot."""
    from collections import defaultdict

    from utils.transformers import safe_jsonb

    buckets: dict[str, list[int]] = defaultdict(lambda: [0, 0])  # key -> [wins, total]
    for t in trades:
        m = safe_jsonb(t.get("alert_metadata")) or {}
        pnl = float(t.get("pnl_points", 0) or 0)
        for flag in ("was_ec", "gated"):
            if flag in m:
                b = buckets[f"{flag}={m[flag]}"]
                b[1] += 1
                if pnl > 0:
                    b[0] += 1
    rows: list[tuple[str, float, str]] = []
    for key in sorted(buckets):
        wins, n = buckets[key]
        if n > 0:
            rows.append((f"WR {key} (n={n})", wins / n, "0.0%"))
    return rows


def _build_trades_sheet(
    ws: Worksheet,
    trades: list[TradeRowWithContext],
    exits_by_trade: dict[UUID, list[TradeExitRow]],
    pt: tzinfo,
    multiplier: int,
    summary: Mapping[str, JsonValue] | None = None,
    anomaly_report: AnomalyReport | None = None,
) -> None:
    """Build the Trades sheet with one row per trade."""
    bold = _BOLD

    headers = [
        "Trade ID",
        "Opened",
        "Closed",
        "Duration",
        "Source",
        "Direction",
        "Ticker",
        "Entry Price",
        "Exit Price",
        "PnL Points",
        "PnL ($)",
        "Exit Reason",
        "Quantity",
        "Max DD (pts)",
        "Peak P&L (pts)",
        "Anomalies",
        *_FVG_META_HEADERS,
    ]

    for col, header in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col, value=header)
        cell.font = bold

    for row_idx, trade in enumerate(trades, 2):
        opened_at = trade.get("opened_at")
        closed_at = trade.get("closed_at")
        pnl_dollars = get_trade_pnl_dollars(trade)

        trade_id = trade["id"]
        trade_exits = exits_by_trade.get(trade_id, [])
        exit_reason = trade_exits[0].get("exit_reason", "") if trade_exits else ""

        direction = trade.get("direction", "")
        is_bearish = direction.lower() in ("bearish", "short")
        dir_font = _RED_FONT if is_bearish else _GREEN_FONT
        pnl_pts = round(float(trade.get("pnl_points", 0) or 0), 2)

        dur_minutes: float | None = None
        if opened_at and closed_at:
            dur_seconds = (closed_at - opened_at).total_seconds()
            dur_minutes = dur_seconds / 60.0

        ws.cell(row=row_idx, column=1, value=str(trade_id)[:8])
        _write_dt(ws, row_idx, 2, opened_at, pt)
        _write_dt(ws, row_idx, 3, closed_at, pt)
        if dur_minutes is not None:
            ws.cell(row=row_idx, column=4, value=round(dur_minutes, 1))
        ws.cell(row=row_idx, column=5, value=_get_trade_source(trade))
        dir_cell = ws.cell(row=row_idx, column=6, value=direction)
        dir_cell.font = dir_font
        ws.cell(row=row_idx, column=7, value=trade.get("ticker", ""))

        entry_cell = ws.cell(row=row_idx, column=8, value=float(trade.get("entry_price", 0)))
        entry_cell.number_format = _PRICE_FMT
        exit_cell = ws.cell(row=row_idx, column=9, value=float(trade.get("exit_price", 0) or 0))
        exit_cell.number_format = _PRICE_FMT

        pts_cell = ws.cell(row=row_idx, column=10, value=pnl_pts)
        pts_cell.font = _GREEN_FONT if pnl_pts > 0 else _RED_FONT if pnl_pts < 0 else _DEFAULT_FONT

        pnl_cell = ws.cell(row=row_idx, column=11, value=round(pnl_dollars, 2))
        pnl_cell.number_format = _CURRENCY_FMT
        pnl_cell.font = (
            _GREEN_FONT if pnl_dollars > 0 else _RED_FONT if pnl_dollars < 0 else _DEFAULT_FONT
        )

        ws.cell(row=row_idx, column=12, value=exit_reason)
        ws.cell(row=row_idx, column=13, value=trade.get("initial_quantity", 1))
        ws.cell(
            row=row_idx, column=14, value=round(float(trade.get("max_drawdown_pts", 0) or 0), 2)
        )
        ws.cell(row=row_idx, column=15, value=round(float(trade.get("peak_pnl_pts", 0) or 0), 2))

        # FVG* metadata columns (17+), one per _FVG_META_HEADERS entry.
        for j, mval in enumerate(_fvg_meta_values(trade.get("alert_metadata"))):
            ws.cell(row=row_idx, column=17 + j, value=mval).font = _DEFAULT_FONT

        # Anomaly flagging
        if anomaly_report and trade_id in anomaly_report.flagged_trade_ids:
            anomaly_types = [
                a.anomaly_type.value for a in anomaly_report.anomalies_by_trade.get(trade_id, [])
            ]
            ws.cell(row=row_idx, column=16, value=", ".join(anomaly_types))
            for col_idx in range(1, len(headers) + 1):
                ws.cell(row=row_idx, column=col_idx).fill = _ANOMALY_FILL

    _auto_column_width(ws, auto_filter=True, filter_columns=len(headers))

    if anomaly_report and anomaly_report.total_count > 0:
        ws.sheet_properties.tabColor = "C62828"
    ws.freeze_panes = "A2"

    # Stats/charts area sits right of trade data + anomaly + FVG-metadata cols
    # (16 base cols + len(_FVG_META_HEADERS)), with a 2-col gap.
    tbl_col = 16 + len(_FVG_META_HEADERS) + 3
    side_panel_start = 1

    # --- Headline Stats (yellow background, above charts) ---
    _ranking_bg = PatternFill(start_color="FFFFCC", end_color="FFFFCC", fill_type="solid")

    if summary:
        stats_col = tbl_col
        win_rate_val = _num(summary.get("win_rate", 0)) / 100
        stats_rows: list[tuple[str, object, str | None]] = [
            ("Total Trades", summary.get("total_trades", len(trades)), None),
            ("Wins", summary.get("wins", 0), None),
            ("Losses", summary.get("losses", 0), None),
            ("Win Rate", win_rate_val, "0.0%"),
            ("Total P&L", _num(summary.get("total_pnl_dollars", 0)), _CURRENCY_FMT),
            ("Total Points", _num(summary.get("total_points", 0)), None),
            ("Avg Win", _num(summary.get("avg_win_dollars", 0)), _CURRENCY_FMT),
            ("Avg Loss", _num(summary.get("avg_loss_dollars", 0)), _CURRENCY_FMT),
            ("Profit Factor", _num(summary.get("profit_factor", 0)), None),
        ]
        stats_rows.extend(_fvg_flag_wr_rows(trades))
        for i, (label, value, fmt) in enumerate(stats_rows):
            r = side_panel_start + i
            lbl_cell = ws.cell(row=r, column=stats_col, value=label)
            lbl_cell.font = bold
            lbl_cell.fill = _ranking_bg
            val_cell = ws.cell(row=r, column=stats_col + 1, value=value)
            val_cell.fill = _ranking_bg
            if fmt:
                val_cell.number_format = fmt
            # Color P&L values
            if isinstance(value, (int, float)):
                if value > 0:
                    val_cell.font = _GREEN_FONT
                elif value < 0:
                    val_cell.font = _RED_FONT
                else:
                    val_cell.font = _DEFAULT_FONT
            else:
                val_cell.font = _DEFAULT_FONT

        # --- Trade Duration Breakdown (5m buckets, below stats) ---
        dur_start_row = side_panel_start + len(stats_rows) + 2
        dur_col = stats_col

        # Compute durations in minutes
        durations: list[tuple[float, float]] = []  # (minutes, pnl_pts)
        for trade in trades:
            t_opened = trade.get("opened_at")
            t_closed = trade.get("closed_at")
            if t_opened and t_closed:
                delta = (t_closed - t_opened).total_seconds() / 60.0
                if delta > 24 * 60:
                    continue  # skip gap artifacts
                pnl_pts = float(trade.get("pnl_points", 0) or 0)
                durations.append((delta, pnl_pts))

        if durations:
            # Build 5-minute buckets
            max_dur = max(d for d, _ in durations)
            bucket_size = 5
            num_buckets = int(max_dur // bucket_size) + 1
            # Cap at reasonable number of rows, merge tail into last bucket
            max_buckets = 30
            if num_buckets > max_buckets:
                num_buckets = max_buckets

            buckets: list[tuple[str, int, int, int, float]] = []
            for b in range(num_buckets):
                lo = b * bucket_size
                hi = lo + bucket_size
                if b == num_buckets - 1:
                    label = f"{lo}m+"
                    bucket_trades = [(d, p) for d, p in durations if d >= lo]
                else:
                    label = f"{lo}-{hi}m"
                    bucket_trades = [(d, p) for d, p in durations if lo <= d < hi]
                if not bucket_trades:
                    continue
                wins = sum(1 for _, p in bucket_trades if p > 0)
                losses = sum(1 for _, p in bucket_trades if p < 0)
                total_pnl = sum(p for _, p in bucket_trades)
                buckets.append((label, len(bucket_trades), wins, losses, total_pnl))

            dur_headers = ["Duration", "Trades", "Wins", "Losses", "Points"]
            for j, h in enumerate(dur_headers):
                cell = ws.cell(row=dur_start_row, column=dur_col + j, value=h)
                cell.font = bold
                cell.fill = _ranking_bg
            for i, (label, count, wins, losses, pts) in enumerate(buckets):
                r = dur_start_row + 1 + i
                ws.cell(row=r, column=dur_col, value=label).font = _DEFAULT_FONT
                ws.cell(row=r, column=dur_col + 1, value=count).font = _DEFAULT_FONT
                ws.cell(row=r, column=dur_col + 2, value=wins).font = _DEFAULT_FONT
                ws.cell(row=r, column=dur_col + 3, value=losses).font = _DEFAULT_FONT
                pts_cell = ws.cell(row=r, column=dur_col + 4, value=round(pts, 2))
                pts_cell.font = _GREEN_FONT if pts > 0 else _RED_FONT if pts < 0 else _DEFAULT_FONT

        # --- Heatmap: P&L by Trade Open Hour × Source ---
        from collections import defaultdict

        heat_col = stats_col
        heat_sources: list[str] = []
        heat_hours: list[str] = []
        hour_source_pnl: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        hour_source_count: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        for trade in trades:
            opened_at = trade.get("opened_at")
            if not opened_at:
                continue
            opened_pt_dt = opened_at.astimezone(pt)
            # Half-hour buckets so session-edge slices (e.g. the 06:30 RTH-open chop)
            # show as their own row instead of hiding under the hour label.
            hour_str = f"{opened_pt_dt:%H}:{'00' if opened_pt_dt.minute < 30 else '30'}"
            src = _get_trade_source(trade)
            pnl = get_trade_pnl_dollars(trade)
            hour_source_pnl[hour_str][src] += pnl
            hour_source_count[hour_str][src] += 1

        if hour_source_pnl:
            heat_sources = sorted({s for hrs in hour_source_pnl.values() for s in hrs})
            heat_hours = sorted(hour_source_pnl.keys())
            all_vals = [hour_source_pnl[h].get(s, 0) for h in heat_hours for s in heat_sources]
            max_abs = max(abs(v) for v in all_vals) if all_vals else 1
            if max_abs == 0:
                max_abs = 1

            # Place heatmap to the right of duration table
            heat_col = dur_col + len(dur_headers) + 1 if durations else stats_col
            heat_row = dur_start_row
            title_cell = ws.cell(
                row=heat_row, column=heat_col, value="P&L ($) by Trade Open Half-Hour x Source"
            )
            title_cell.font = Font(size=_SZ, bold=True)
            merge_end_col = get_column_letter(heat_col + min(len(heat_sources), 3))
            ws.merge_cells(f"{get_column_letter(heat_col)}{heat_row}:{merge_end_col}{heat_row}")
            heat_row += 1

            ws.column_dimensions[get_column_letter(heat_col)].width = 10
            ws.cell(row=heat_row, column=heat_col, value="Time").font = bold
            for j, src in enumerate(heat_sources):
                ws.cell(row=heat_row, column=heat_col + 1 + j, value=src).font = bold

            for i, hour in enumerate(heat_hours):
                ws.cell(row=heat_row + 1 + i, column=heat_col, value=hour).font = _DEFAULT_FONT
                for j, src in enumerate(heat_sources):
                    val = round(hour_source_pnl[hour].get(src, 0), 2)
                    cell = ws.cell(row=heat_row + 1 + i, column=heat_col + 1 + j)
                    if val == 0:
                        cell.value = "—"
                        cell.font = _DEFAULT_FONT
                    else:
                        cell.value = val
                        cell.number_format = _CURRENCY_FMT
                        intensity = min(abs(val) / max_abs, 1.0)
                        if val > 0:
                            r_c = int(255 - intensity * 120)
                            g_c = int(255 - intensity * 40)
                            b_c = int(255 - intensity * 120)
                        else:
                            r_c = int(255 - intensity * 3)
                            g_c = int(255 - intensity * 140)
                            b_c = int(255 - intensity * 120)
                        hex_color = f"{r_c:02X}{g_c:02X}{b_c:02X}"
                        cell.fill = PatternFill(
                            start_color=hex_color, end_color=hex_color, fill_type="solid"
                        )
                        cell.font = (
                            Font(size=_SZ, color="2E7D32")
                            if val > 0
                            else Font(size=_SZ, color="C62828")
                        )

            # --- Trade Count by Half-Hour × Source (same layout, beneath the P&L heatmap) ---
            # Mirrors the P&L grid cell-for-cell so a slot's sample size is readable at
            # the same position: a big $ on n=1-2 is an outlier; on n=20+ it's structural.
            count_row = heat_row + 1 + len(heat_hours) + 1
            ws.cell(
                row=count_row, column=heat_col, value="Trade Count by Half-Hour x Source"
            ).font = Font(size=_SZ, bold=True)
            ws.merge_cells(f"{get_column_letter(heat_col)}{count_row}:{merge_end_col}{count_row}")
            count_row += 1
            ws.cell(row=count_row, column=heat_col, value="Time").font = bold
            for j, src in enumerate(heat_sources):
                ws.cell(row=count_row, column=heat_col + 1 + j, value=src).font = bold
            for i, hour in enumerate(heat_hours):
                ws.cell(row=count_row + 1 + i, column=heat_col, value=hour).font = _DEFAULT_FONT
                for j, src in enumerate(heat_sources):
                    n = hour_source_count[hour].get(src, 0)
                    cell = ws.cell(row=count_row + 1 + i, column=heat_col + 1 + j)
                    cell.value = n if n else "—"
                    cell.font = _DEFAULT_FONT

        # Auto-width all stats + duration + heatmap columns
        max_heat_col = (heat_col + 1 + len(heat_sources)) if hour_source_pnl else stats_col
        max_side_col = max(
            dur_col + len(dur_headers) if durations else stats_col + 2,
            max_heat_col,
        )
        max_rows = dur_start_row + max(
            len(buckets) + 1 if durations else 0,
            # P&L heatmap + the count matrix stacked beneath it (2 blocks + titles/gap)
            len(heat_hours) * 2 + 5 if hour_source_pnl else 0,
        )
        for ci in range(stats_col, max_side_col):
            if ci == heat_col:
                continue
            cl = get_column_letter(ci)
            mx = 0
            for r in range(side_panel_start, max_rows + 1):
                cv = ws.cell(row=r, column=ci).value
                if cv is not None:
                    mx = max(mx, len(str(cv)))
            cur_w = ws.column_dimensions[cl].width or 0
            new_w = min(int((mx + 2) * 1.3), 52)
            if new_w > cur_w:
                ws.column_dimensions[cl].width = new_w


def _build_trades_charts(
    ws: Worksheet,
    trades: list[TradeRowWithContext],
    exits_by_trade: dict[UUID, list[TradeExitRow]],
    pt: tzinfo,
) -> None:
    """Build Trade charts on a separate sheet."""
    bold = _BOLD

    from collections import defaultdict

    from openpyxl.chart import BarChart, Reference
    from openpyxl.chart.text import RichText
    from openpyxl.drawing.text import CharacterProperties, Paragraph, ParagraphProperties

    _cfont = CharacterProperties(sz=1400)
    _cpp = ParagraphProperties(defRPr=_cfont)
    _crtp = RichText(p=[Paragraph(pPr=_cpp)])

    def _style_chart(chart: BarChart) -> None:
        chart.y_axis.majorGridlines = None
        chart.x_axis.txPr = _crtp
        chart.x_axis.delete = False
        chart.x_axis.tickLblPos = "low"
        chart.y_axis.txPr = _crtp
        if chart.legend:
            chart.legend.txPr = _crtp

    # Collect data
    dir_by_source: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    exit_by_source: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for trade in trades:
        src = _get_trade_source(trade)
        direction = trade.get("direction", "unknown")
        dir_by_source[src][direction] += 1
        for ex in exits_by_trade.get(trade["id"], []):
            reason = ex.get("exit_reason", "")
            if reason:
                exit_by_source[src][reason] += 1

    if not dir_by_source:
        return

    chart_col = 1
    tbl_col = 18
    chart_row = 3
    tbl_row = 1

    # --- Table + Chart 1: Direction by Source (stacked) ---
    all_sources = sorted(dir_by_source.keys())
    all_dirs = sorted({d for dirs in dir_by_source.values() for d in dirs})

    ws.cell(row=tbl_row, column=tbl_col, value="Source").font = bold
    for j, d in enumerate(all_dirs):
        ws.cell(row=tbl_row, column=tbl_col + 1 + j, value=d).font = bold
    tbl_row += 1
    dir_data_start = tbl_row
    for src in all_sources:
        ws.cell(row=tbl_row, column=tbl_col, value=src)
        for j, d in enumerate(all_dirs):
            ws.cell(row=tbl_row, column=tbl_col + 1 + j, value=dir_by_source[src].get(d, 0))
        tbl_row += 1
    dir_data_end = tbl_row - 1

    c1 = BarChart()
    c1.type = "col"
    c1.grouping = "stacked"
    c1.overlap = 100
    c1.style = 10
    c1.title = "Direction by Source"
    c1.y_axis.title = "Count"
    data_ref = Reference(
        ws,
        min_col=tbl_col + 1,
        max_col=tbl_col + len(all_dirs),
        min_row=1,
        max_row=dir_data_end,
    )
    cats_ref = Reference(ws, min_col=tbl_col, min_row=dir_data_start, max_row=dir_data_end)
    c1.add_data(data_ref, titles_from_data=True)
    c1.set_categories(cats_ref)
    c1.width = 28
    c1.height = 16
    _style_chart(c1)
    ws.add_chart(c1, f"{get_column_letter(chart_col)}{chart_row}")
    chart_row += 35
    tbl_row += 1

    # --- Table + Chart 2: Points by Source ---
    pts_by_source: dict[str, float] = defaultdict(float)
    for trade in trades:
        src = _get_trade_source(trade)
        pts_by_source[src] += float(trade.get("pnl_points", 0) or 0)

    if pts_by_source:
        pts_tbl_start = tbl_row
        ws.cell(row=tbl_row, column=tbl_col, value="Source").font = bold
        ws.cell(row=tbl_row, column=tbl_col + 1, value="Points").font = bold
        tbl_row += 1
        sorted_pts = sorted(pts_by_source.items(), key=lambda x: x[1], reverse=True)
        for src, pts in sorted_pts:
            ws.cell(row=tbl_row, column=tbl_col, value=src)
            c = ws.cell(row=tbl_row, column=tbl_col + 1, value=round(pts, 1))
            c.font = _GREEN_FONT if pts > 0 else _RED_FONT if pts < 0 else _DEFAULT_FONT
            tbl_row += 1
        pts_data_end = tbl_row - 1

        c2 = BarChart()
        c2.type = "col"
        c2.style = 10
        c2.title = "Points by Source"
        c2.y_axis.title = "Points"
        data_ref = Reference(ws, min_col=tbl_col + 1, min_row=pts_tbl_start, max_row=pts_data_end)
        cats_ref = Reference(ws, min_col=tbl_col, min_row=pts_tbl_start + 1, max_row=pts_data_end)
        c2.add_data(data_ref, titles_from_data=True)
        c2.set_categories(cats_ref)
        c2.width = 28
        c2.height = 16
        c2.x_axis.delete = False
        c2.x_axis.tickLblPos = "low"
        c2.legend = None
        _style_chart(c2)
        # Color bars: red base for negatives, override positives to green
        if c2.series:
            from openpyxl.chart.series import DataPoint

            c2.series[0].graphicalProperties.solidFill = "C62828"
            c2.series[0].invertIfNegative = False
            for i, (_, pts) in enumerate(sorted_pts):
                if pts > 0:
                    dp = DataPoint(idx=i)
                    dp.graphicalProperties.solidFill = "2E7D32"
                    c2.series[0].data_points.append(dp)
        ws.add_chart(c2, f"{get_column_letter(chart_col)}{chart_row}")
        chart_row += 35
        tbl_row += 1

    _auto_column_width(ws)
    _widen_chart_col(ws, "F", 75)


def _build_qualifications_sheet(
    ws: Worksheet,
    qualifications: list[QualificationExportRow],
    pt: tzinfo,
) -> None:
    """Build the Alert Qualifications sheet."""
    bold = _BOLD

    headers = [
        "Timestamp",
        "Source",
        "Ticker",
        "Direction",
        "Price",
        "Action",
        "Skip Reason",
    ]

    for col, header in enumerate(headers, 1):
        ws.cell(row=1, column=col, value=header).font = bold

    row_idx = 2
    for qual in qualifications:
        # Skip ticker mismatch rows entirely
        skip_reason = qual.get("trade_skip_reason", "") or ""
        if skip_reason.startswith("alert_ticker_mismatch"):
            continue

        alert_ts = qual.get("alert_timestamp")

        # Parse action from qualification_details
        details = qual.get("qualification_details")
        if isinstance(details, str):
            details = json.loads(details)
        action = details.get("action", "unknown") if isinstance(details, dict) else "unknown"

        _write_dt(ws, row_idx, 1, alert_ts, pt)
        ws.cell(row=row_idx, column=2, value=qual.get("source", ""))
        ws.cell(row=row_idx, column=3, value=qual.get("ticker", ""))
        direction = qual.get("direction", "")
        dir_cell = ws.cell(row=row_idx, column=4, value=direction)
        if direction.lower() in ("bearish", "short"):
            dir_cell.font = _RED_FONT
        elif direction.lower() in ("bullish", "long"):
            dir_cell.font = _GREEN_FONT

        price_cell = ws.cell(row=row_idx, column=5, value=float(qual.get("price", 0) or 0))
        price_cell.number_format = _PRICE_FMT

        action_cell = ws.cell(row=row_idx, column=6, value=action)
        if action == "trade":
            action_cell.font = _GREEN_FONT
        elif action == "skip":
            action_cell.font = _RED_FONT

        display_reason = (
            "outside_allowed_window"
            if skip_reason.startswith("outside_allowed_window")
            else skip_reason
        )
        ws.cell(row=row_idx, column=7, value=display_reason)

        # Hide outside_allowed_window rows by default
        if "outside_allowed_window" in skip_reason:
            ws.row_dimensions[row_idx].hidden = True

        row_idx += 1

    _auto_column_width(ws, auto_filter=True)
    ws.freeze_panes = "A2"


def _build_qualifications_charts(
    ws: Worksheet,
    qualifications: list[QualificationExportRow],
) -> None:
    """Build Alert Qualification charts on a separate sheet (immune to data filtering)."""
    bold = _BOLD

    from collections import Counter, defaultdict

    from openpyxl.chart import BarChart, Reference
    from openpyxl.chart.label import DataLabelList
    from openpyxl.chart.text import RichText
    from openpyxl.drawing.text import CharacterProperties, Paragraph, ParagraphProperties

    _cfont = CharacterProperties(sz=1400)
    _cpp = ParagraphProperties(defRPr=_cfont)
    _crtp = RichText(p=[Paragraph(pPr=_cpp)])

    # Collect data (excluding ticker mismatches)
    actions: list[str] = []
    sources: list[str] = []
    skip_reasons: list[str] = []
    action_by_source: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))

    for qual in qualifications:
        sr = qual.get("trade_skip_reason", "") or ""
        if sr.startswith("alert_ticker_mismatch"):
            continue
        details = qual.get("qualification_details")
        if isinstance(details, str):
            details = json.loads(details)
        act = str(details.get("action", "unknown")) if isinstance(details, dict) else "unknown"
        src = str(qual.get("source", "Unknown"))
        actions.append(act)
        sources.append(src)
        action_by_source[src][act] += 1
        if sr:
            skip_reasons.append(sr.split(":")[0].strip())
        elif act == "trade":
            skip_reasons.append("trade")

    if not actions:
        return

    def _style_chart(chart: BarChart) -> None:
        chart.dataLabels = DataLabelList()
        chart.dataLabels.showVal = True
        chart.dataLabels.showCatName = False
        chart.dataLabels.showSerName = False
        chart.dataLabels.showLegendKey = False
        chart.x_axis.txPr = _crtp
        chart.y_axis.txPr = _crtp
        chart.y_axis.majorGridlines = None
        if chart.legend:
            chart.legend.txPr = _crtp

    # Vertical layout: charts in col A, data tables to the right
    chart_col = 1
    tbl_col = 18
    chart_row = 3
    tbl_row = 1

    # --- Table + Chart 1: Alerts by Source ---
    src_counts = Counter(sources).most_common()
    ws.cell(row=tbl_row, column=tbl_col, value="Source").font = bold
    ws.cell(row=tbl_row, column=tbl_col + 1, value="Count").font = bold
    tbl_row += 1
    for src, count in src_counts:
        ws.cell(row=tbl_row, column=tbl_col, value=src)
        ws.cell(row=tbl_row, column=tbl_col + 1, value=count)
        tbl_row += 1
    src_data_end = tbl_row - 1

    c1 = BarChart()
    c1.type = "col"
    c1.style = 10
    c1.title = "Alerts by Source"
    c1.y_axis.title = "Count"
    data_ref = Reference(ws, min_col=tbl_col + 1, min_row=1, max_row=src_data_end)
    cats_ref = Reference(ws, min_col=tbl_col, min_row=2, max_row=src_data_end)
    c1.add_data(data_ref, titles_from_data=True)
    c1.set_categories(cats_ref)
    c1.width = 28
    c1.height = 16
    c1.x_axis.delete = False
    c1.x_axis.tickLblPos = "low"
    _style_chart(c1)
    ws.add_chart(c1, f"{get_column_letter(chart_col)}{chart_row}")
    chart_row += 35
    tbl_row += 1

    # --- Table + Chart 2: Skip Reasons ---
    reason_counts = (
        [(r, c) for r, c in Counter(skip_reasons).most_common() if r != "outside_allowed_window"]
        if skip_reasons
        else []
    )
    if reason_counts:
        reason_tbl_start = tbl_row
        ws.cell(row=tbl_row, column=tbl_col, value="Qualification Result").font = bold
        ws.cell(row=tbl_row, column=tbl_col + 1, value="Count").font = bold
        tbl_row += 1
        for reason, count in reason_counts:
            ws.cell(row=tbl_row, column=tbl_col, value=reason)
            ws.cell(row=tbl_row, column=tbl_col + 1, value=count)
            tbl_row += 1
        reason_data_end = tbl_row - 1

        c2 = BarChart()
        c2.type = "col"
        c2.style = 10
        c2.title = "Qualification Results\n(outside_allowed_window not shown)"
        c2.y_axis.title = "Count"
        data_ref = Reference(
            ws, min_col=tbl_col + 1, min_row=reason_tbl_start, max_row=reason_data_end
        )
        cats_ref = Reference(
            ws, min_col=tbl_col, min_row=reason_tbl_start + 1, max_row=reason_data_end
        )
        c2.add_data(data_ref, titles_from_data=True)
        c2.set_categories(cats_ref)
        c2.width = 28
        c2.height = 16
        c2.x_axis.delete = False
        c2.x_axis.tickLblPos = "low"
        c2.legend = None
        _style_chart(c2)
        ws.add_chart(c2, f"{get_column_letter(chart_col)}{chart_row}")
        chart_row += 35
        tbl_row += 1

    # --- Table + Chart 3: Action by Source (stacked) ---
    all_sources = sorted(action_by_source.keys())
    active_actions = sorted(
        {a for acts in action_by_source.values() for a, c in acts.items() if c > 0}
    )
    if active_actions:
        pivot_tbl_start = tbl_row
        ws.cell(row=tbl_row, column=tbl_col, value="Source").font = bold
        for j, act in enumerate(active_actions):
            ws.cell(row=tbl_row, column=tbl_col + 1 + j, value=act).font = bold
        tbl_row += 1
        for src in all_sources:
            ws.cell(row=tbl_row, column=tbl_col, value=src)
            for j, act in enumerate(active_actions):
                ws.cell(
                    row=tbl_row, column=tbl_col + 1 + j, value=action_by_source[src].get(act, 0)
                )
            tbl_row += 1
        pivot_data_end = tbl_row - 1

        c3 = BarChart()
        c3.type = "col"
        c3.grouping = "stacked"
        c3.overlap = 100
        c3.style = 10
        c3.title = "Action by Source"
        c3.y_axis.title = "Count"
        c3.y_axis.majorGridlines = None
        data_ref = Reference(
            ws,
            min_col=tbl_col + 1,
            max_col=tbl_col + len(active_actions),
            min_row=pivot_tbl_start,
            max_row=pivot_data_end,
        )
        cats_ref = Reference(
            ws, min_col=tbl_col, min_row=pivot_tbl_start + 1, max_row=pivot_data_end
        )
        c3.add_data(data_ref, titles_from_data=True)
        c3.set_categories(cats_ref)
        c3.width = 28
        c3.height = 16
        c3.x_axis.txPr = _crtp
        c3.x_axis.delete = False
        c3.x_axis.tickLblPos = "low"
        c3.y_axis.txPr = _crtp
        if c3.legend:
            c3.legend.txPr = _crtp
        ws.add_chart(c3, f"{get_column_letter(chart_col)}{chart_row}")

    _auto_column_width(ws)
    _widen_chart_col(ws, "A", 140)


def _build_daily_sheet(
    ws: Worksheet,
    summary: Mapping[str, JsonValue],
    run: BacktestRunRow | None = None,
) -> None:
    """Build the Daily Summary sheet."""
    bold = _BOLD

    # Run metadata at top-right (yellow background)
    if run:
        _ranking_bg = PatternFill(start_color="FFFFCC", end_color="FFFFCC", fill_type="solid")
        meta_col = 19
        meta_rows: list[tuple[str, object]] = [
            ("Profile", run.get("profile_name", "")),
            ("Ticker", run.get("ticker", "")),
            ("Quantity", run.get("quantity", 1)),
            ("Date Range", f"{run.get('date_range_start')} to {run.get('date_range_end')}"),
            ("Backtest Run", str(run.get("id", ""))[:8]),
        ]
        for i, (label, value) in enumerate(meta_rows):
            r = 1 + i
            lbl = ws.cell(row=r, column=meta_col, value=label)
            lbl.font = bold
            lbl.fill = _ranking_bg
            val = ws.cell(row=r, column=meta_col + 1, value=value)
            val.font = _DEFAULT_FONT
            val.fill = _ranking_bg

    daily_results = summary.get("daily_results", [])
    if isinstance(daily_results, str):
        daily_results = json.loads(daily_results)
    if not isinstance(daily_results, list):
        return

    headers = [
        "Date",
        "Trades",
        "Disqual",
        "Max Open",
        "Wins",
        "Losses",
        "Win Rate",
        "Points",
        "P&L ($)",
        "Carryover",
        "Session P&L ($)",
        "Max DD (pts)",
        "Max DD ($)",
        "CB",
        "CB Time",
        "CB Trades Closed",
        "CB P&L at Trigger",
    ]

    for col, header in enumerate(headers, 1):
        ws.cell(row=1, column=col, value=header).font = bold

    for row_idx, day in enumerate(daily_results, 2):
        if not isinstance(day, dict):
            continue
        ws.cell(row=row_idx, column=1, value=day.get("date", ""))
        ws.cell(row=row_idx, column=2, value=day.get("total_trades", 0))
        ws.cell(row=row_idx, column=3, value=day.get("disqual_count", 0))
        ws.cell(row=row_idx, column=4, value=day.get("max_open", 0))
        ws.cell(row=row_idx, column=5, value=day.get("wins", 0))
        ws.cell(row=row_idx, column=6, value=day.get("losses", 0))

        win_rate = _num(day.get("win_rate", 0))
        wr_cell = ws.cell(row=row_idx, column=7, value=win_rate / 100 if win_rate else 0)
        wr_cell.number_format = "0%"

        pts_val = round(_num(day.get("total_points", 0)), 1)
        pts_cell = ws.cell(row=row_idx, column=8, value=pts_val)
        pts_cell.font = _GREEN_FONT if pts_val > 0 else _RED_FONT if pts_val < 0 else _DEFAULT_FONT

        pnl_val = round(_num(day.get("total_pnl_dollars", 0)), 2)
        pnl_cell = ws.cell(row=row_idx, column=9, value=pnl_val)
        pnl_cell.number_format = _CURRENCY_FMT
        pnl_cell.font = _GREEN_FONT if pnl_val > 0 else _RED_FONT if pnl_val < 0 else _DEFAULT_FONT

        # Carryover P&L (trades opened prior session, closed in this one)
        carryover_pnl = round(_num(day.get("carryover_pnl_dollars", 0)), 2)
        if carryover_pnl != 0:
            co_cell = ws.cell(row=row_idx, column=10, value=carryover_pnl)
            co_cell.number_format = _CURRENCY_FMT
            co_cell.font = (
                _GREEN_FONT
                if carryover_pnl > 0
                else _RED_FONT
                if carryover_pnl < 0
                else _DEFAULT_FONT
            )

        # Session P&L = trades opened this day + carryover
        session_pnl = round(pnl_val + carryover_pnl, 2)
        if carryover_pnl != 0:
            sp_cell = ws.cell(row=row_idx, column=11, value=session_pnl)
            sp_cell.number_format = _CURRENCY_FMT
            sp_cell.font = (
                _GREEN_FONT if session_pnl > 0 else _RED_FONT if session_pnl < 0 else _DEFAULT_FONT
            )

        # Max drawdown
        dd_pts = day.get("max_drawdown_points")
        dd_dol = day.get("max_drawdown")
        dd_pts_val = round(_num(dd_pts), 1) if dd_pts is not None else None
        dd_pts_cell = ws.cell(
            row=row_idx,
            column=12,
            value=dd_pts_val if dd_pts_val is not None else "",
        )
        if dd_pts_val is not None and dd_pts_val < 0:
            dd_pts_cell.font = _RED_FONT

        dd_dol_val = round(_num(dd_dol), 2) if dd_dol is not None else None
        dd_cell = ws.cell(
            row=row_idx,
            column=13,
            value=dd_dol_val if dd_dol_val is not None else "",
        )
        if dd_dol_val is not None:
            dd_cell.number_format = _CURRENCY_FMT
            if dd_dol_val < 0:
                dd_cell.font = _RED_FONT

        # Circuit breaker
        cb = day.get("circuit_breaker")
        if isinstance(cb, str):
            cb = json.loads(cb)
        if isinstance(cb, dict) and cb.get("triggered"):
            ws.cell(row=row_idx, column=14, value="Yes")
            cb_time = cb.get("triggered_at", "")
            if cb_time:
                from datetime import datetime as dt

                try:
                    cb_dt = dt.fromisoformat(str(cb_time))
                    cb_time = cb_dt.astimezone(pytz.timezone(TIMEZONE_PT)).strftime("%H:%M:%S")
                except (ValueError, TypeError):
                    pass
            ws.cell(row=row_idx, column=15, value=cb_time)
            ws.cell(row=row_idx, column=16, value=cb.get("trades_closed", 0))
            cb_pnl_val = round(_num(cb.get("daily_pnl_at_trigger", 0)), 2)
            cb_pnl_cell = ws.cell(row=row_idx, column=17, value=cb_pnl_val)
            cb_pnl_cell.number_format = _CURRENCY_FMT
            cb_pnl_cell.font = (
                _GREEN_FONT if cb_pnl_val > 0 else _RED_FONT if cb_pnl_val < 0 else _DEFAULT_FONT
            )

    _auto_column_width(ws, auto_filter=True, filter_columns=len(headers))
    ws.freeze_panes = "A2"

    # --- Sorted ranking tables: P&L, Points, Win Rate — side by side ---
    if not daily_results:
        return

    days_data: list[dict[str, object]] = []
    for day in daily_results:
        if not isinstance(day, dict):
            continue
        days_data.append(
            {
                "date": str(day.get("date", "")),
                "pnl": round(_num(day.get("total_pnl_dollars", 0)), 2),
                "points": round(_num(day.get("total_points", 0)), 1),
                "win_rate": round(_num(day.get("win_rate", 0)), 1),
            }
        )

    if not days_data:
        return

    base_col = 22  # first table starts here, each table is 2 cols + 1 gap

    # --- Table 1: P&L ($) sorted best to worst ---
    col = base_col
    pnl_sorted = sorted(days_data, key=lambda d: float(d["pnl"]), reverse=True)  # type: ignore[arg-type]
    ws.cell(row=1, column=col, value="Date").font = bold
    ws.cell(row=1, column=col + 1, value="P&L ($)").font = bold
    for i, d in enumerate(pnl_sorted):
        ws.cell(row=2 + i, column=col, value=d["date"])
        val = float(d["pnl"])  # type: ignore[arg-type]
        c = ws.cell(row=2 + i, column=col + 1, value=val)
        c.number_format = _CURRENCY_FMT
        c.font = _GREEN_FONT if val > 0 else _RED_FONT if val < 0 else _DEFAULT_FONT
    # Total row
    _top_border = Border(top=Side(style="thin"))
    pnl_total_row = 2 + len(pnl_sorted)
    lbl = ws.cell(row=pnl_total_row, column=col, value="Total")
    lbl.font = bold
    lbl.alignment = Alignment(horizontal="right")
    lbl.border = _top_border
    pnl_total = sum(float(d["pnl"]) for d in pnl_sorted)  # type: ignore[arg-type,misc]
    tc = ws.cell(row=pnl_total_row, column=col + 1, value=round(pnl_total, 2))
    tc.number_format = _CURRENCY_FMT
    tc.font = Font(size=_SZ, bold=True, color="2E7D32" if pnl_total >= 0 else "C62828")
    tc.border = _top_border

    # --- Table 2: Points sorted best to worst ---
    col = base_col + 3
    pts_sorted = sorted(days_data, key=lambda d: float(d["points"]), reverse=True)  # type: ignore[arg-type]
    ws.cell(row=1, column=col, value="Date").font = bold
    ws.cell(row=1, column=col + 1, value="Points").font = bold
    for i, d in enumerate(pts_sorted):
        ws.cell(row=2 + i, column=col, value=d["date"])
        val = float(d["points"])  # type: ignore[arg-type]
        c = ws.cell(row=2 + i, column=col + 1, value=val)
        c.font = _GREEN_FONT if val > 0 else _RED_FONT if val < 0 else _DEFAULT_FONT
    # Total row
    pts_total_row = 2 + len(pts_sorted)
    lbl = ws.cell(row=pts_total_row, column=col, value="Total")
    lbl.font = bold
    lbl.alignment = Alignment(horizontal="right")
    lbl.border = _top_border
    pts_total = sum(float(d["points"]) for d in pts_sorted)  # type: ignore[arg-type,misc]
    tc = ws.cell(row=pts_total_row, column=col + 1, value=round(pts_total, 1))
    tc.font = Font(size=_SZ, bold=True, color="2E7D32" if pts_total >= 0 else "C62828")
    tc.border = _top_border

    # --- Table 3: Win Rate sorted best to worst ---
    col = base_col + 6
    wr_sorted = sorted(days_data, key=lambda d: float(d["win_rate"]), reverse=True)  # type: ignore[arg-type]
    ws.cell(row=1, column=col, value="Date").font = bold
    ws.cell(row=1, column=col + 1, value="Win Rate").font = bold
    for i, d in enumerate(wr_sorted):
        ws.cell(row=2 + i, column=col, value=d["date"])
        wr_val = float(d["win_rate"]) / 100  # type: ignore[arg-type]
        c = ws.cell(row=2 + i, column=col + 1, value=wr_val)
        c.number_format = "0%"
        if wr_val < 0.40:
            c.font = _RED_FONT

    # Background fill for the ranking area (yellow for data, white for total row)
    _ranking_bg = PatternFill(start_color="FFFFCC", end_color="FFFFCC", fill_type="solid")
    _white_bg = PatternFill(start_color="FFFFFF", end_color="FFFFFF", fill_type="solid")
    total_row = 2 + len(days_data)
    last_col = base_col + 7  # 3 tables × (2 data cols) + 2 gap cols = 8 cols total
    for r in range(1, total_row + 1):
        bg = _white_bg if r == total_row else _ranking_bg
        for ci in range(base_col, last_col + 1):
            cell = ws.cell(row=r, column=ci)
            cell.fill = bg

    # Auto-width and font for ranking table columns
    for c_idx in range(base_col, last_col + 1):
        cl = get_column_letter(c_idx)
        mx = 0
        for row_cells in ws.iter_rows(min_col=c_idx, max_col=c_idx):
            for cell in row_cells:
                if cell.value is not None:
                    mx = max(mx, len(str(cell.value)))
                if cell.font.size is None or cell.font.size == 11:
                    f = cell.font
                    cell.font = Font(
                        size=_SZ,
                        bold=f.bold,
                        italic=f.italic,
                        color=f.color,
                        underline=f.underline,
                        strikethrough=f.strike,
                    )
        ws.column_dimensions[cl].width = min(int((mx + 2) * 1.3), 52)

    # Narrow the Win Rate value column
    wr_val_col = get_column_letter(base_col + 7)
    ws.column_dimensions[wr_val_col].width = 10


def _build_exits_sheet(
    ws: Worksheet,
    trades: list[TradeRowWithContext],
    exits_by_trade: dict[UUID, list[TradeExitRow]],
    pt: tzinfo,
    multiplier: int,
) -> None:
    """Build the Trade Exits sheet with one row per exit (partial exit detail)."""
    bold = _BOLD

    headers = [
        "Opened",
        "Source",
        "Direction",
        "Entry Price",
        "Exit Sequence",
        "Exit Price",
        "Quantity",
        "Exit Reason",
        "PnL Points",
        "PnL ($)",
        "Closed",
    ]

    for col, header in enumerate(headers, 1):
        ws.cell(row=1, column=col, value=header).font = bold

    row_idx = 2
    for trade in trades:
        trade_id = trade["id"]
        trade_exits = exits_by_trade.get(trade_id, [])
        if not trade_exits:
            continue

        opened_at = trade.get("opened_at")
        entry_price = float(trade.get("entry_price", 0))
        direction = trade.get("direction", "")

        is_bearish = direction.lower() in ("bearish", "short")
        dir_font = _RED_FONT if is_bearish else _GREEN_FONT

        for ex in trade_exits:
            _write_dt(ws, row_idx, 1, opened_at, pt)
            ws.cell(
                row=row_idx,
                column=2,
                value=_get_trade_source(trade),
            )
            dir_cell = ws.cell(row=row_idx, column=3, value=direction)
            dir_cell.font = dir_font

            entry_c = ws.cell(row=row_idx, column=4, value=entry_price)
            entry_c.number_format = _PRICE_FMT
            ws.cell(row=row_idx, column=5, value=ex.get("exit_sequence", 0))
            exit_price = float(ex.get("exit_price", 0))
            exit_c = ws.cell(row=row_idx, column=6, value=exit_price)
            exit_c.number_format = _PRICE_FMT
            qty = ex.get("quantity", 1)
            ws.cell(row=row_idx, column=7, value=qty)
            ws.cell(row=row_idx, column=8, value=ex.get("exit_reason", ""))
            pnl_pts = float(ex.get("pnl_points", 0))
            pts_cell = ws.cell(row=row_idx, column=9, value=round(pnl_pts, 2))
            pts_cell.font = (
                _GREEN_FONT if pnl_pts > 0 else _RED_FONT if pnl_pts < 0 else _DEFAULT_FONT
            )

            pnl_dollars = pnl_pts * multiplier * qty
            pnl_cell = ws.cell(row=row_idx, column=10, value=round(pnl_dollars, 2))
            pnl_cell.number_format = _CURRENCY_FMT
            pnl_cell.font = (
                _GREEN_FONT if pnl_dollars > 0 else _RED_FONT if pnl_dollars < 0 else _DEFAULT_FONT
            )

            _write_dt(ws, row_idx, 11, ex.get("closed_at"), pt)
            row_idx += 1

    _auto_column_width(ws, auto_filter=True)
    ws.freeze_panes = "A2"


def _build_exits_charts(
    ws: Worksheet,
    trades: list[TradeRowWithContext],
    exits_by_trade: dict[UUID, list[TradeExitRow]],
) -> None:
    """Build Trade Exit charts on a separate sheet."""
    bold = _BOLD

    # Charts — all summary tables in one column block, charts stacked vertically
    from collections import Counter, defaultdict

    from openpyxl.chart import BarChart, Reference

    # First pass: collect raw TP reasons to find the top 5
    _raw_tp_counts: Counter[str] = Counter()
    for trade in trades:
        for ex in exits_by_trade.get(trade["id"], []):
            reason = ex.get("exit_reason", "")
            if reason.startswith("tp:") and reason not in ("tp:fallback", "tp:mac_1m200sma_exit"):
                _raw_tp_counts[reason] += 1
    _top_tp_list = [r for r, _ in _raw_tp_counts.most_common(5)]
    _top_tp = frozenset(_top_tp_list)
    _exit_color_map = dict(_EXIT_COLORS)
    for i, tp_name in enumerate(_top_tp_list):
        _exit_color_map[tp_name] = _TP_COLORS[i] if i < len(_TP_COLORS) else _EXIT_COLOR_DEFAULT

    def _group_exit_reason(reason: str) -> str:
        """Top 5 TP exits get their own entry; rest grouped as tp:other."""
        if reason in ("tp:fallback", "tp:mac_1m200sma_exit"):
            return reason
        if reason in _top_tp:
            return reason
        if reason.startswith("tp:"):
            return "tp:other"
        return reason

    exit_reasons: list[str] = []
    sources: list[str] = []
    for trade in trades:
        src = _get_trade_source(trade)
        for ex in exits_by_trade.get(trade["id"], []):
            reason = ex.get("exit_reason", "")
            if reason:
                exit_reasons.append(_group_exit_reason(reason))
                sources.append(src)

    # Build pivot data (needed by chart 3)
    pivot: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    if exit_reasons and sources:
        for trade in trades:
            src = _get_trade_source(trade)
            for ex in exits_by_trade.get(trade["id"], []):
                reason = ex.get("exit_reason", "")
                if reason:
                    pivot[src][_group_exit_reason(reason)] += 1

    # Vertical layout: charts in col A, data tables to the right
    chart_col = 1
    tbl_col = 18
    chart_row = 3
    tbl_row = 1
    from openpyxl.chart.label import DataLabelList

    from openpyxl.chart.text import RichText
    from openpyxl.drawing.text import CharacterProperties, Paragraph, ParagraphProperties

    _chart_font = CharacterProperties(sz=1400)  # 14pt in hundredths
    _chart_pp = ParagraphProperties(defRPr=_chart_font)
    _chart_rtp = RichText(p=[Paragraph(pPr=_chart_pp)])

    from openpyxl.chart.series import DataPoint

    def _style_chart(chart: BarChart) -> None:
        chart.dataLabels = DataLabelList()
        chart.dataLabels.showVal = True
        chart.dataLabels.showCatName = False
        chart.dataLabels.showSerName = False
        chart.dataLabels.showLegendKey = False
        chart.x_axis.txPr = _chart_rtp
        chart.y_axis.txPr = _chart_rtp
        chart.y_axis.majorGridlines = None
        if chart.legend:
            chart.legend.txPr = _chart_rtp

    # --- Table + Chart 1: Exits by Reason ---
    if exit_reasons:
        reason_counts = Counter(exit_reasons).most_common()
        ws.cell(row=tbl_row, column=tbl_col, value="Exit Reason").font = bold
        ws.cell(row=tbl_row, column=tbl_col + 1, value="Count").font = bold
        tbl_row += 1
        for reason, count in reason_counts:
            ws.cell(row=tbl_row, column=tbl_col, value=reason)
            ws.cell(row=tbl_row, column=tbl_col + 1, value=count)
            tbl_row += 1
        reason_data_end = tbl_row - 1

        c1 = BarChart()
        c1.type = "col"
        c1.style = 10
        c1.title = "Exits by Reason"
        c1.y_axis.title = "Count"
        data_ref = Reference(ws, min_col=tbl_col + 1, min_row=1, max_row=reason_data_end)
        cats_ref = Reference(ws, min_col=tbl_col, min_row=2, max_row=reason_data_end)
        c1.add_data(data_ref, titles_from_data=True)
        c1.set_categories(cats_ref)
        c1.width = 28
        c1.height = 20
        _style_chart(c1)
        if c1.legend:
            c1.legend.position = "b"
        # Color each bar by exit reason — for single-series bar chart,
        # we need to color individual data points
        if c1.series:
            for i, (reason, _) in enumerate(reason_counts):
                color = _exit_color_map.get(reason, _EXIT_COLOR_DEFAULT)
                pt = DataPoint(idx=i)
                pt.graphicalProperties.solidFill = color
                c1.series[0].data_points.append(pt)
        ws.add_chart(c1, f"{get_column_letter(chart_col)}{chart_row}")
        chart_row += 35
        tbl_row += 1

    # --- Table + Chart 2: Exit Reason by Source (stacked) ---
    if exit_reasons and sources:
        all_sources = sorted(pivot.keys())
        active_reasons = sorted({r for s in all_sources for r, c in pivot[s].items() if c > 0})

        if active_reasons:
            pivot_tbl_start = tbl_row
            ws.cell(row=tbl_row, column=tbl_col, value="Source").font = bold
            for j, reason in enumerate(active_reasons):
                ws.cell(row=tbl_row, column=tbl_col + 1 + j, value=reason).font = bold
            tbl_row += 1
            for src in all_sources:
                ws.cell(row=tbl_row, column=tbl_col, value=src)
                for j, reason in enumerate(active_reasons):
                    ws.cell(row=tbl_row, column=tbl_col + 1 + j, value=pivot[src].get(reason, 0))
                tbl_row += 1
            pivot_data_end = tbl_row - 1

            c2 = BarChart()
            c2.type = "col"
            c2.grouping = "stacked"
            c2.overlap = 100
            c2.style = 10
            c2.title = "Exit Reason by Source"
            c2.y_axis.title = "Count"
            c2.y_axis.majorGridlines = None
            data_ref = Reference(
                ws,
                min_col=tbl_col + 1,
                max_col=tbl_col + len(active_reasons),
                min_row=pivot_tbl_start,
                max_row=pivot_data_end,
            )
            cats_ref = Reference(
                ws, min_col=tbl_col, min_row=pivot_tbl_start + 1, max_row=pivot_data_end
            )
            c2.add_data(data_ref, titles_from_data=True)
            c2.set_categories(cats_ref)
            c2.width = 28
            c2.height = 28
            c2.x_axis.txPr = _chart_rtp
            c2.x_axis.delete = False
            c2.x_axis.tickLblPos = "low"
            c2.y_axis.txPr = _chart_rtp
            # Shrink plot area to 55% height, leaving room for legend below
            from openpyxl.chart.layout import Layout, ManualLayout

            c2.layout = Layout(manualLayout=ManualLayout(x=0.05, y=0.05, w=0.9, h=0.55))
            if c2.legend:
                c2.legend.txPr = _chart_rtp
                c2.legend.position = "b"
            # Apply same colors to stacked series
            _color_exit_series(c2, active_reasons, _exit_color_map)
            ws.add_chart(c2, f"{get_column_letter(chart_col)}{chart_row}")

    _auto_column_width(ws)
    _widen_chart_col(ws, "A", 140)


def _build_config_sheet(ws: Worksheet, config: Mapping[str, JsonValue]) -> None:
    """Build the Config sheet showing the EFFECTIVE config a run used.

    config_snapshot stores the base profile plus a separate `_settings_override`
    sub-tree (what the backtest request changed). Rather than dump both — which
    leaves the base `management.*` row showing the profile value while the real,
    overridden value hides in a `_settings_override.*` row at the bottom — we
    deep-merge the override onto the base and flatten the result, so each setting
    appears once with the value actually used, marked if a run override changed it.
    """
    from utils.dict_utils import deep_merge

    bold = _BOLD

    base = {k: v for k, v in config.items() if k != "_settings_override"}
    raw_override = config.get("_settings_override")
    override: dict[str, JsonValue] = raw_override if isinstance(raw_override, dict) else {}
    effective = deep_merge(base, override) if override else base

    # Leaf keys (dot-notation) the run override carried — marks them on the
    # effective rows. Per-run modalities (e.g. disallow_gated_trade_alerts) ride
    # in here every run, which is expected: the mark reads as "set per run".
    ov_flat: list[tuple[str, str]] = []
    _flatten_dict(override, "", ov_flat)
    overridden_keys = {k for k, _ in ov_flat}

    ws.cell(row=1, column=1, value="Setting").font = bold
    ws.cell(row=1, column=2, value="Value").font = bold
    ws.cell(row=1, column=3, value="Overridden").font = bold

    override_fill = PatternFill(start_color="FFF3CD", end_color="FFF3CD", fill_type="solid")

    flat: list[tuple[str, str]] = []
    _flatten_dict(effective, "", flat)

    for row_idx, (key, value) in enumerate(flat, 2):
        ws.cell(row=row_idx, column=1, value=key)
        ws.cell(row=row_idx, column=2, value=value)
        if key in overridden_keys:
            ws.cell(row=row_idx, column=3, value="✓ run override")
            for ci in (1, 2, 3):
                ws.cell(row=row_idx, column=ci).fill = override_fill

    _auto_column_width(ws)
    ws.freeze_panes = "A2"


def _flatten_dict(d: Mapping[str, JsonValue], prefix: str, out: list[tuple[str, str]]) -> None:
    """Flatten a nested dict into dot-notation key-value pairs."""
    for key, value in d.items():
        full_key = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            _flatten_dict(value, full_key, out)
        elif isinstance(value, list):
            out.append((full_key, json.dumps(value)))
        else:
            out.append((full_key, str(value) if value is not None else ""))


def _build_data_availability_sheet(
    ws: Worksheet, data_availability: Mapping[str, JsonValue]
) -> None:
    """Build the Data Availability sheet with price coverage per day."""
    bold = _BOLD

    price_coverage = data_availability.get("price_coverage", [])
    if isinstance(price_coverage, str):
        price_coverage = json.loads(price_coverage)
    if not isinstance(price_coverage, list):
        return

    headers = [
        "Date",
        "Coverage %",
        "Expected Points",
        "Covered Points",
        "Check Range",
        "Significant Gaps",
        "Minor Gap Count",
        "Minor Missing Points",
    ]

    for col, header in enumerate(headers, 1):
        ws.cell(row=1, column=col, value=header).font = bold

    for row_idx, cov in enumerate(price_coverage, 2):
        if not isinstance(cov, dict):
            continue
        ws.cell(row=row_idx, column=1, value=cov.get("date", ""))
        pct = _num(cov.get("coverage_pct", 0))
        pct_cell = ws.cell(row=row_idx, column=2, value=pct / 100 if pct else 0)
        pct_cell.number_format = "0.0%"
        ws.cell(row=row_idx, column=3, value=cov.get("expected_points", 0))
        ws.cell(row=row_idx, column=4, value=cov.get("covered_points", 0))
        ws.cell(row=row_idx, column=5, value=cov.get("check_range", ""))

        sig_gaps = cov.get("significant_gaps", [])
        gap_strs = []
        if isinstance(sig_gaps, list):
            for gap in sig_gaps:
                if isinstance(gap, dict):
                    gap_strs.append(
                        f"{gap.get('start', '')} - {gap.get('end', '')} ({gap.get('duration', '')})"
                    )
        ws.cell(row=row_idx, column=6, value="; ".join(gap_strs) if gap_strs else "")
        ws.cell(row=row_idx, column=7, value=cov.get("minor_gap_count", 0))
        ws.cell(row=row_idx, column=8, value=cov.get("minor_missing_points", 0))

    _auto_column_width(ws, auto_filter=True)
    ws.freeze_panes = "A2"


def _auto_column_width(
    ws: Worksheet, auto_filter: bool = False, filter_columns: int | None = None
) -> None:
    """Auto-size columns based on content width, optionally add auto-filter.

    Args:
        ws: Worksheet to process.
        auto_filter: Whether to add auto-filter.
        filter_columns: Number of data table columns to restrict autofilter to.
            When set, autofilter covers only columns A through this count,
            preventing side-panel data from being hidden by filters.

    Also ensures all cells without an explicit font get the default size.
    """
    for col_cells in ws.columns:
        max_length = 0
        col_letter = get_column_letter(col_cells[0].column)
        for cell in col_cells:
            if cell.value is not None:
                max_length = max(max_length, len(str(cell.value)))
            # Ensure all cells get the default font size
            if cell.font.size is None or cell.font.size == 11:
                f = cell.font
                cell.font = Font(
                    size=_SZ,
                    bold=f.bold,
                    italic=f.italic,
                    color=f.color,
                    underline=f.underline,
                    strikethrough=f.strike,
                )
        ws.column_dimensions[col_letter].width = min(int((max_length + 2) * 1.3), 52)
    if auto_filter and ws.dimensions:
        if filter_columns:
            last_col = get_column_letter(filter_columns)
            ws.auto_filter.ref = f"A1:{last_col}{ws.max_row}"
        else:
            ws.auto_filter.ref = ws.dimensions
