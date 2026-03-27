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
from openpyxl.styles import Font, numbers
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
from utils.instruments import get_contract_multiplier, get_trade_pnl_dollars


def _num(val: JsonValue, default: float = 0) -> float:
    """Extract a numeric value from a JsonValue, returning default if not numeric."""
    if isinstance(val, (int, float)):
        return float(val)
    return default


async def generate_backtest_export(
    run_id: UUID,
    db_pool: asyncpg.Pool,
) -> tuple[BytesIO, str]:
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

    profile_name = run.get("profile_name") or "unknown"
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

    # --- Sheet 1: Summary ---
    ws_summary = wb.active
    assert ws_summary is not None
    ws_summary.title = "Summary"
    _build_summary_sheet(ws_summary, run, summary, all_trades, multiplier)

    # --- Sheet 2: Trades ---
    ws_trades = wb.create_sheet("Trades")
    _build_trades_sheet(ws_trades, all_trades, exits_by_trade, pt, multiplier)

    # --- Sheet 3: Alert Qualifications ---
    ws_quals = wb.create_sheet("Alert Qualifications")
    _build_qualifications_sheet(ws_quals, qualifications, pt)

    # --- Sheet 4: Daily Summary ---
    ws_daily = wb.create_sheet("Daily Summary")
    _build_daily_sheet(ws_daily, summary)

    # --- Sheet 5: Trade Exits (partial closes) ---
    ws_exits = wb.create_sheet("Trade Exits")
    _build_exits_sheet(ws_exits, all_trades, exits_by_trade, pt, multiplier)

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
    date_range = f"{date_start}_{date_end}" if date_start != date_end else str(date_start)
    filename = f"backtest_{profile_name}_{date_range}.xlsx"

    return buffer, filename


def _build_summary_sheet(
    ws: Worksheet,
    run: BacktestRunRow,
    summary: Mapping[str, JsonValue],
    trades: list[TradeRowWithContext],
    multiplier: int,
) -> None:
    """Build the Summary sheet with key-value pairs and breakdowns."""
    bold = Font(bold=True)

    # Key-value summary
    kv_rows: list[tuple[str, JsonValue]] = [
        ("Profile", run.get("profile_name", "")),
        ("Ticker", run.get("ticker", "")),
        ("Quantity", run.get("quantity", 1)),
        ("Date Range", f"{run.get('date_range_start')} to {run.get('date_range_end')}"),
        ("Status", run.get("status", "")),
        ("", ""),
        ("Total Trades", summary.get("total_trades", len(trades))),
        ("Wins", summary.get("wins", 0)),
        ("Losses", summary.get("losses", 0)),
        ("Win Rate", f"{summary.get('win_rate', 0):.1f}%"),
        ("Total P&L ($)", summary.get("total_pnl_dollars", 0)),
        ("Total Points", summary.get("total_points", 0)),
        ("Avg Win ($)", summary.get("avg_win_dollars", 0)),
        ("Avg Loss ($)", summary.get("avg_loss_dollars", 0)),
        ("Profit Factor", summary.get("profit_factor", 0)),
    ]

    for row_idx, (label, value) in enumerate(kv_rows, 1):
        ws.cell(row=row_idx, column=1, value=label).font = bold
        ws.cell(row=row_idx, column=2, value=value)

    next_row = len(kv_rows) + 2

    # Source breakdown
    source_breakdown = summary.get("source_breakdown", {})
    if isinstance(source_breakdown, dict) and source_breakdown:
        ws.cell(row=next_row, column=1, value="Trade Alert Types").font = bold
        next_row += 1
        ws.cell(row=next_row, column=1, value="Source").font = bold
        ws.cell(row=next_row, column=2, value="Count").font = bold
        next_row += 1
        for source, count in sorted(source_breakdown.items()):
            ws.cell(row=next_row, column=1, value=source)
            ws.cell(row=next_row, column=2, value=count)
            next_row += 1
        next_row += 1

    # Exit breakdown
    exit_breakdown = summary.get("exit_breakdown", {})
    if isinstance(exit_breakdown, dict) and exit_breakdown:
        ws.cell(row=next_row, column=1, value="Exit Breakdown").font = bold
        next_row += 1
        ws.cell(row=next_row, column=1, value="Exit Reason").font = bold
        ws.cell(row=next_row, column=2, value="Count").font = bold
        next_row += 1
        for reason, count in sorted(exit_breakdown.items()):
            ws.cell(row=next_row, column=1, value=reason)
            ws.cell(row=next_row, column=2, value=count)
            next_row += 1
        next_row += 1

    # Disqual breakdown
    disqual = summary.get("disqual_breakdown", {})
    if isinstance(disqual, str):
        disqual = json.loads(disqual)
    if isinstance(disqual, dict) and _num(disqual.get("total_disqualified", 0)) > 0:
        ws.cell(row=next_row, column=1, value="Disqualified Alerts").font = bold
        ws.cell(row=next_row, column=2, value=disqual["total_disqualified"])
        next_row += 1
        by_reason = disqual.get("by_reason", {})
        if isinstance(by_reason, dict):
            ws.cell(row=next_row, column=1, value="Reason").font = bold
            ws.cell(row=next_row, column=2, value="Count").font = bold
            next_row += 1
            for reason, count in sorted(by_reason.items()):
                ws.cell(row=next_row, column=1, value=reason)
                ws.cell(row=next_row, column=2, value=count)
                next_row += 1

    _auto_column_width(ws)
    ws.freeze_panes = "A1"


def _build_trades_sheet(
    ws: Worksheet,
    trades: list[TradeRowWithContext],
    exits_by_trade: dict[UUID, list[TradeExitRow]],
    pt: tzinfo,
    multiplier: int,
) -> None:
    """Build the Trades sheet with one row per trade."""
    bold = Font(bold=True)

    headers = [
        "Date",
        "Time",
        "Source",
        "Direction",
        "Ticker",
        "Entry Price",
        "Exit Price",
        "PnL Points",
        "PnL ($)",
        "Exit Reason",
        "Quantity",
        "Tags",
        "Opened At",
        "Closed At",
    ]

    for col, header in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col, value=header)
        cell.font = bold

    for row_idx, trade in enumerate(trades, 2):
        opened_at = trade.get("opened_at")
        closed_at = trade.get("closed_at")
        pnl_dollars = get_trade_pnl_dollars(trade)

        # Get primary exit reason from exits
        trade_id = trade["id"]
        trade_exits = exits_by_trade.get(trade_id, [])
        exit_reason = trade_exits[0].get("exit_reason", "") if trade_exits else ""

        opened_pt = opened_at.astimezone(pt) if opened_at else None

        ws.cell(row=row_idx, column=1, value=opened_pt.strftime("%Y-%m-%d") if opened_pt else "")
        ws.cell(row=row_idx, column=2, value=opened_pt.strftime("%H:%M:%S") if opened_pt else "")
        ws.cell(
            row=row_idx,
            column=3,
            value=trade.get("alert_source") or ("Manual" if trade.get("manual") else "Unknown"),
        )
        ws.cell(row=row_idx, column=4, value=trade.get("direction", ""))
        ws.cell(row=row_idx, column=5, value=trade.get("ticker", ""))
        ws.cell(row=row_idx, column=6, value=float(trade.get("entry_price", 0)))
        ws.cell(row=row_idx, column=7, value=float(trade.get("exit_price", 0) or 0))
        ws.cell(row=row_idx, column=8, value=round(float(trade.get("pnl_points", 0) or 0), 2))

        pnl_cell = ws.cell(row=row_idx, column=9, value=round(pnl_dollars, 2))
        pnl_cell.number_format = numbers.FORMAT_NUMBER_COMMA_SEPARATED1

        ws.cell(row=row_idx, column=10, value=exit_reason)
        ws.cell(row=row_idx, column=11, value=trade.get("initial_quantity", 1))
        ws.cell(row=row_idx, column=12, value=trade.get("tags", ""))

        ws.cell(
            row=row_idx,
            column=13,
            value=opened_at.isoformat() if opened_at else "",
        )
        ws.cell(
            row=row_idx,
            column=14,
            value=closed_at.isoformat() if closed_at else "",
        )

    _auto_column_width(ws)
    ws.freeze_panes = "A2"


def _build_qualifications_sheet(
    ws: Worksheet,
    qualifications: list[QualificationExportRow],
    pt: tzinfo,
) -> None:
    """Build the Alert Qualifications sheet."""
    bold = Font(bold=True)

    headers = [
        "Date",
        "Time",
        "Source",
        "Ticker",
        "Direction",
        "Price",
        "Action",
        "Skip Reason",
    ]

    for col, header in enumerate(headers, 1):
        ws.cell(row=1, column=col, value=header).font = bold

    for row_idx, qual in enumerate(qualifications, 2):
        alert_ts = qual.get("alert_timestamp")
        alert_pt = alert_ts.astimezone(pt) if alert_ts else None

        # Parse action from qualification_details
        details = qual.get("qualification_details")
        if isinstance(details, str):
            details = json.loads(details)
        action = details.get("action", "unknown") if isinstance(details, dict) else "unknown"

        ws.cell(row=row_idx, column=1, value=alert_pt.strftime("%Y-%m-%d") if alert_pt else "")
        ws.cell(row=row_idx, column=2, value=alert_pt.strftime("%H:%M:%S") if alert_pt else "")
        ws.cell(row=row_idx, column=3, value=qual.get("source", ""))
        ws.cell(row=row_idx, column=4, value=qual.get("ticker", ""))
        ws.cell(row=row_idx, column=5, value=qual.get("direction", ""))
        ws.cell(row=row_idx, column=6, value=float(qual.get("price", 0) or 0))
        ws.cell(row=row_idx, column=7, value=action)
        ws.cell(row=row_idx, column=8, value=qual.get("trade_skip_reason", ""))

    _auto_column_width(ws)
    ws.freeze_panes = "A2"


def _build_daily_sheet(ws: Worksheet, summary: Mapping[str, JsonValue]) -> None:
    """Build the Daily Summary sheet."""
    bold = Font(bold=True)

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

        ws.cell(row=row_idx, column=8, value=round(_num(day.get("total_points", 0)), 1))

        pnl_cell = ws.cell(
            row=row_idx, column=9, value=round(_num(day.get("total_pnl_dollars", 0)), 2)
        )
        pnl_cell.number_format = numbers.FORMAT_NUMBER_COMMA_SEPARATED1

    _auto_column_width(ws)
    ws.freeze_panes = "A2"


def _build_exits_sheet(
    ws: Worksheet,
    trades: list[TradeRowWithContext],
    exits_by_trade: dict[UUID, list[TradeExitRow]],
    pt: tzinfo,
    multiplier: int,
) -> None:
    """Build the Trade Exits sheet with one row per exit (partial exit detail)."""
    bold = Font(bold=True)

    headers = [
        "Trade Date",
        "Source",
        "Direction",
        "Entry Price",
        "Exit Sequence",
        "Exit Price",
        "Quantity",
        "Exit Reason",
        "PnL Points",
        "PnL ($)",
        "Closed At",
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
        opened_pt = opened_at.astimezone(pt) if opened_at else None
        entry_price = float(trade.get("entry_price", 0))
        direction = trade.get("direction", "")

        for ex in trade_exits:
            ws.cell(
                row=row_idx,
                column=1,
                value=opened_pt.strftime("%Y-%m-%d") if opened_pt else "",
            )
            ws.cell(
                row=row_idx,
                column=2,
                value=trade.get("alert_source") or ("Manual" if trade.get("manual") else "Unknown"),
            )
            ws.cell(row=row_idx, column=3, value=direction)
            ws.cell(row=row_idx, column=4, value=entry_price)
            ws.cell(row=row_idx, column=5, value=ex.get("exit_sequence", 0))
            exit_price = float(ex.get("exit_price", 0))
            ws.cell(row=row_idx, column=6, value=exit_price)
            qty = ex.get("quantity", 1)
            ws.cell(row=row_idx, column=7, value=qty)
            ws.cell(row=row_idx, column=8, value=ex.get("exit_reason", ""))
            pnl_pts = float(ex.get("pnl_points", 0))
            ws.cell(row=row_idx, column=9, value=round(pnl_pts, 2))
            pnl_dollars = pnl_pts * multiplier * qty
            pnl_cell = ws.cell(row=row_idx, column=10, value=round(pnl_dollars, 2))
            pnl_cell.number_format = numbers.FORMAT_NUMBER_COMMA_SEPARATED1
            closed_at = ex.get("closed_at")
            ws.cell(
                row=row_idx,
                column=11,
                value=closed_at.isoformat() if closed_at else "",
            )
            row_idx += 1

    _auto_column_width(ws)
    ws.freeze_panes = "A2"


def _build_config_sheet(ws: Worksheet, config: Mapping[str, JsonValue]) -> None:
    """Build the Config sheet with flattened key-value pairs from config_snapshot."""
    bold = Font(bold=True)

    ws.cell(row=1, column=1, value="Setting").font = bold
    ws.cell(row=1, column=2, value="Value").font = bold

    flat: list[tuple[str, str]] = []
    _flatten_dict(config, "", flat)

    for row_idx, (key, value) in enumerate(flat, 2):
        ws.cell(row=row_idx, column=1, value=key)
        ws.cell(row=row_idx, column=2, value=value)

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
    bold = Font(bold=True)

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

    _auto_column_width(ws)
    ws.freeze_panes = "A2"


def _auto_column_width(ws: Worksheet) -> None:
    """Auto-size columns based on content width."""
    for col_cells in ws.columns:
        max_length = 0
        col_letter = get_column_letter(col_cells[0].column)
        for cell in col_cells:
            if cell.value is not None:
                max_length = max(max_length, len(str(cell.value)))
        ws.column_dimensions[col_letter].width = min(max_length + 2, 40)
