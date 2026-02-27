"""
Alerts Backfill Router

Handles CSV file uploads for historical alert data ingestion.
Supports trade_alerts, levels, zones, and conditions.

Trade alerts are stored as-is without qualification. Qualification happens
when a backtest is run on the imported data.

Endpoints:
- POST /alerts/backfill/preview - Preview CSV before committing
- POST /alerts/backfill/upload - Commit CSV upload to database
"""

import csv
import io
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Literal, Optional, cast

from fastapi import APIRouter, Depends, File, UploadFile
from pydantic import BaseModel

from context import invalidate_cache_for_date
from domain.types import (
    BackfillConditionRow,
    BackfillLevelAlertRow,
    BackfillLevelRow,
    BackfillRow,
    BackfillTradeAlertRow,
    BackfillZoneRow,
)
from repositories import Repositories
from schemas.alerts import TradeAlertRequest
from services.alerts import TradeAlertService
from services.alerts._parser import KDL_DISPLAY_NAMES, MA_DISPLAY_NAMES, parse_trade_alert
from utils.dependencies import get_repositories
from utils.exceptions import ValidationError
from utils.ticker import normalize_ticker

router = APIRouter(prefix="/alerts/backfill", tags=["Alerts"])


def _clean_price(raw: str) -> Decimal:
    """Parse a price string, stripping currency formatting ($, commas)."""
    return Decimal(raw.replace("$", "").replace(",", ""))


# Type definitions
DataType = Literal["trade_alerts", "levels", "zones", "conditions", "level_alerts", "auto"]

# Source prefix to data type mapping for smart routing
SOURCE_TO_TYPE: dict[str, DataType] = {
    # Trade alerts
    "REV": "trade_alerts",
    "REVM": "trade_alerts",
    "MAC": "trade_alerts",
    "ORB": "trade_alerts",
    "FVGREV": "trade_alerts",
    "FVGMO": "trade_alerts",
    "HLS": "trade_alerts",
    # Levels
    "MA": "levels",
    "KDL": "levels",
    "POC": "levels",
    "RVW": "levels",
    "2DVW": "levels",
    # Zones
    "FVGNEW": "zones",
    "FVGFILL": "zones",
    "SUP": "zones",
    "RES": "zones",
    "SUPFILL": "zones",
    "RESFILL": "zones",
    # Conditions
    "COND": "conditions",
    # Level alerts (proximity alerts)
    "LVLALERT": "level_alerts",
}


class UploadPreview(BaseModel):  # type: ignore[explicit-any]  # Pydantic BaseModel
    """Preview of CSV data before ingestion"""

    filename: str
    data_type: str
    total_rows: int
    date_range: dict[str, str]  # {"start": "2024-01-01", "end": "2024-01-31"}
    sample_rows: list[dict[str, str]]  # Stringified preview rows for display
    settings: Optional[dict[str, str]] = None


class UploadResult(BaseModel):  # type: ignore[explicit-any]  # Pydantic BaseModel
    """Result of CSV ingestion"""

    filename: str
    data_type: str
    total_rows: int
    replaced: int  # Records deleted before insert (same source + date range)
    inserted: int
    skipped_duplicates: int
    skipped_zero_price: int
    errors: int
    date_range: dict[str, str]


def detect_type_from_source_prefix(message: str) -> Optional[DataType]:
    """
    Detect data type from the source prefix in the CSV fields.

    New format: timestamp,source,ticker,... where source indicates the data type.
    The timestamp is ISO format (YYYY-MM-DDTHH:MM:SS) from Pine Script time_close.

    Returns None if source prefix not recognized.
    """
    if not message or "," not in message:
        return None

    parts = message.split(",")
    if len(parts) < 2:
        return None

    # First field might be timestamp (ISO format) or source prefix
    first_field = parts[0].strip()

    # Check if first field looks like an ISO timestamp (contains 'T' and colons)
    if "T" in first_field and ":" in first_field:
        # New format: timestamp is first, source is second
        second_field = parts[1].strip()
        # Check if second field is pipe-delimited (e.g., "KDL|MES!|...")
        if "|" in second_field:
            source = second_field.split("|")[0].upper()
        else:
            source = second_field.upper()
    else:
        # Legacy format: source is first
        source = first_field.upper()

    return SOURCE_TO_TYPE.get(source)


def parse_csv_rows(
    content: str, data_type: DataType
) -> tuple[dict[str, list[BackfillRow]], dict[str, str], list[str]]:
    """
    Parse CSV content based on data type.

    If data_type is "auto", detects type from source prefix in each row.
    Returns: (parsed_rows_by_type, settings_dict, error_messages)

    For "auto" mode, parsed_rows_by_type is a dict mapping data type to list of rows.
    For specific types, it's a dict with single key matching data_type.
    """
    reader = csv.DictReader(io.StringIO(content))
    rows = list(reader)

    if not rows:
        raise ValidationError("CSV file is empty", code="EMPTY_CSV")

    settings: dict[str, str] = {}
    data_rows: dict[str, list[BackfillRow]] = {}
    errors: list[str] = []
    start_idx = 0

    # Check for SETTINGS row (first row)
    first_message = rows[0].get("Message", "")
    if first_message.startswith("SETTINGS:"):
        settings_str = first_message.replace("SETTINGS:", "").strip()
        for pair in settings_str.split(","):
            if "=" in pair:
                key, value = pair.split("=", 1)
                settings[key.strip()] = value.strip()
        start_idx = 1

    # Check for header row (contains column names in Message)
    if len(rows) > start_idx:
        second_message = rows[start_idx].get("Message", "")
        if "ticker" in second_message.lower() and "," in second_message:
            start_idx += 1

    # Parse data rows based on type
    for i, row in enumerate(rows[start_idx:], start=start_idx + 1):
        try:
            message = row.get("Message", "").strip()

            # Determine row type
            if data_type == "auto":
                row_type = detect_type_from_source_prefix(message)
                if not row_type:
                    errors.append(f"Row {i}: Unknown source prefix, skipping")
                    continue
            else:
                row_type = data_type

            parsed = parse_row_by_type(row, row_type)
            if parsed:
                if row_type not in data_rows:
                    data_rows[row_type] = []
                if isinstance(parsed, list):
                    data_rows[row_type].extend(parsed)
                else:
                    data_rows[row_type].append(parsed)
        except ValueError as e:
            errors.append(f"Row {i}: {e}")

    return data_rows, settings, errors


def parse_row_by_type(
    row: dict[str, str],
    data_type: DataType,  # row from csv.DictReader
) -> Optional[BackfillRow | list[BackfillRow]]:
    """
    Parse a single row based on data type.

    New format (timestamp first, then source prefix):
    - trade_alerts: pipe-delimited message (parsed by alert_parser)
    - levels: timestamp,source,ticker,level_name,price,display_name
    - zones: timestamp,source,ticker,zone_name,top_price,bottom_price
    - conditions: timestamp,source,ticker,condition_name,value
    - level_alerts: timestamp,source,ticker,level_name,level_price,current_price,distance,proximity_type

    The timestamp is the bar CLOSE time (when the alert was confirmed), embedded by Pine Script.
    """
    message = row.get("Message", "").strip()
    if not message:
        raise ValueError("Empty Message field")

    parts = [p.strip() for p in message.split(",")]

    # Extract timestamp from first field (ISO format from Pine Script's time_close)
    # Format: YYYY-MM-DDTHH:MM:SS (e.g., 2026-01-22T06:35:00)
    try:
        timestamp = datetime.fromisoformat(parts[0])
        # Shift parts to skip the timestamp field
        parts = parts[1:]
    except (ValueError, IndexError):
        raise ValueError(
            f"Missing or invalid timestamp in first field. Expected ISO format (e.g., 2026-01-22T06:35:00). "
            f"Got: '{parts[0] if parts else 'empty'}'. Update your TradingView indicator to include timestamp."
        )

    if data_type == "trade_alerts":
        if len(parts) == 1 and "|" in parts[0]:
            # New unified format: pipe-delimited alert message
            # Delegate to shared parser (handles REV, MAC, ORB, FVGREV formats)
            tv_alert_message = parts[0]
            parsed = parse_trade_alert(tv_alert_message)

            if not parsed.get("ticker") or not parsed.get("source"):
                raise ValueError(f"Failed to parse trade alert: {tv_alert_message}")

            raw_direction = parsed.get("direction")
            if not raw_direction:
                raise ValueError(f"Missing direction in trade alert: {tv_alert_message}")

            price = parsed.get("price")
            if price is None:
                raise ValueError(f"Missing price in trade alert: {tv_alert_message}")

            source = str(parsed["source"])
            ticker = normalize_ticker(str(parsed["ticker"]))
        else:
            # Legacy comma-separated: source,ticker,direction,price,...
            # Field order differs from pipe-delimited format, so extract directly
            if len(parts) < 4:
                raise ValueError(
                    f"Missing source prefix. Expected format: SOURCE,ticker,direction,price,... "
                    f"Got {len(parts)} fields. Update your TradingView indicator."
                )

            source = parts[0]
            ticker = normalize_ticker(parts[1])
            raw_direction = parts[2]
            try:
                price = float(_clean_price(parts[3]))
            except (InvalidOperation, ValueError) as e:
                raise ValueError(f"Invalid number: {e}")

            tv_alert_message = f"{source}|{ticker}|{raw_direction}|{price}"

        # Trade alerts use bullish/bearish (market sentiment), not long/short (position direction)
        if raw_direction not in ("bullish", "bearish"):
            if raw_direction == "long":
                raw_direction = "bullish"
            elif raw_direction == "short":
                raw_direction = "bearish"
            else:
                raise ValueError(f"Invalid direction: {raw_direction}")

        direction = cast(Literal["bullish", "bearish"], raw_direction)

        result: BackfillTradeAlertRow = {
            "created_at": timestamp,
            "ticker": ticker,
            "direction": direction,
            "price": Decimal(str(price)),
            "source": source,
            "tv_alert_message": tv_alert_message,
        }
        return result

    elif data_type == "levels":
        # Check for pipe-delimited format (new unified format from TradingView)
        # Format: KDL|ticker|level_name|price|display_name
        if len(parts) == 1 and "|" in parts[0]:
            tv_alert_message = parts[0]
            level_parts = tv_alert_message.split("|")

            if len(level_parts) < 4:
                raise ValueError(
                    f"Expected at least 4 pipe-delimited fields, got {len(level_parts)}: {tv_alert_message}"
                )

            source = level_parts[0]
            ticker = normalize_ticker(level_parts[1])
            level_name = level_parts[2]
            try:
                price = _clean_price(level_parts[3])
            except InvalidOperation as e:
                raise ValueError(f"Invalid price: {e}")
            # Use canonical display names to match live webhook parser
            if source == "KDL" and level_name in KDL_DISPLAY_NAMES:
                display_name = KDL_DISPLAY_NAMES[level_name]
            elif len(level_parts) >= 5:
                display_name = level_parts[4]
            else:
                display_name = MA_DISPLAY_NAMES.get(level_name, level_name)
        else:
            # Legacy comma-separated format: source,ticker,level_name,price,display_name
            if len(parts) < 5:
                raise ValueError(f"Expected 5 fields, got {len(parts)}")

            source = parts[0]
            ticker = normalize_ticker(parts[1])
            level_name = parts[2]
            try:
                price = _clean_price(parts[3])
            except InvalidOperation as e:
                raise ValueError(f"Invalid price: {e}")
            display_name = parts[4]
            tv_alert_message = message

        # RVW source: transform raw period name to canonical form
        # Pine Script sends "M", "Q", "Y" but storage expects "rvw_m", "rvw_q", "rvw_y"
        # Must match live parser logic in _parser.py (_parse_rvw_alert)
        if source.upper() == "RVW":
            level_name = f"rvw_{level_name.lower().replace('+', 'p').replace('-', 'm')}"

        return {
            "created_at": timestamp,
            "ticker": ticker,
            "name": level_name,
            "price": price,
            "display_name": display_name,
            "source": source,
            "tv_alert_message": tv_alert_message,
        }

    elif data_type == "zones":
        # Check for pipe-delimited format (new unified format from TradingView)
        if len(parts) == 1 and "|" in parts[0]:
            tv_alert_message = parts[0]
            zone_parts = tv_alert_message.split("|")
            source = zone_parts[0].upper()

            # FVGNEW: single new zone confirmed
            # Format: FVGNEW|ticker|demand|top|bottom
            if source == "FVGNEW":
                if len(zone_parts) < 5:
                    raise ValueError(f"FVGNEW needs 5 fields: {tv_alert_message}")
                ticker = normalize_ticker(zone_parts[1])
                zone_name = zone_parts[2].lower()  # demand or supply
                try:
                    top_price = _clean_price(zone_parts[3])
                    bottom_price = _clean_price(zone_parts[4])
                except InvalidOperation as e:
                    raise ValueError(f"Invalid price: {e}")
                return BackfillZoneRow(
                    created_at=timestamp,
                    ticker=ticker,
                    name=zone_name,
                    top_price=top_price,
                    bottom_price=bottom_price,
                    source="FVGNEW",
                    tv_alert_message=tv_alert_message,
                )

            # FVGFILL: zone invalidation
            # Format: FVGFILL|ticker|demand|top|bottom
            if source == "FVGFILL":
                if len(zone_parts) < 5:
                    raise ValueError(f"FVGFILL needs 5 fields: {tv_alert_message}")
                ticker = normalize_ticker(zone_parts[1])
                zone_name = zone_parts[2].lower()  # demand or supply
                try:
                    top_price = _clean_price(zone_parts[3])
                    bottom_price = _clean_price(zone_parts[4])
                except InvalidOperation as e:
                    raise ValueError(f"Invalid price: {e}")
                return BackfillZoneRow(
                    created_at=timestamp,
                    ticker=ticker,
                    name=zone_name,
                    top_price=top_price,
                    bottom_price=bottom_price,
                    source="FVGFILL",
                    tv_alert_message=tv_alert_message,
                )

            # SUP/RES: consolidation S/R zones
            # Format: SUP|ticker|top|bottom or RES|ticker|top|bottom
            if source in ("SUP", "RES"):
                if len(zone_parts) < 4:
                    raise ValueError(f"{source} needs 4 fields: {tv_alert_message}")
                ticker = normalize_ticker(zone_parts[1])
                zone_name = "support" if source == "SUP" else "resistance"
                try:
                    top_price = _clean_price(zone_parts[2])
                    bottom_price = _clean_price(zone_parts[3])
                except InvalidOperation as e:
                    raise ValueError(f"Invalid price: {e}")
                return BackfillZoneRow(
                    created_at=timestamp,
                    ticker=ticker,
                    name=zone_name,
                    top_price=top_price,
                    bottom_price=bottom_price,
                    source=source,
                    tv_alert_message=tv_alert_message,
                )

            # SUPFILL/RESFILL: S/R zone invalidation
            # Format: SUPFILL|ticker|top|bottom or RESFILL|ticker|top|bottom
            if source in ("SUPFILL", "RESFILL"):
                if len(zone_parts) < 4:
                    raise ValueError(f"{source} needs 4 fields: {tv_alert_message}")
                ticker = normalize_ticker(zone_parts[1])
                zone_name = "support" if source == "SUPFILL" else "resistance"
                try:
                    top_price = _clean_price(zone_parts[2])
                    bottom_price = _clean_price(zone_parts[3])
                except InvalidOperation as e:
                    raise ValueError(f"Invalid price: {e}")
                return BackfillZoneRow(
                    created_at=timestamp,
                    ticker=ticker,
                    name=zone_name,
                    top_price=top_price,
                    bottom_price=bottom_price,
                    source=source,
                    tv_alert_message=tv_alert_message,
                )

            # Skip non-zone sources (e.g., FVGREV trade alerts mixed in zone CSV)
            if source not in ("FVGNEW", "FVGFILL", "SUP", "RES", "SUPFILL", "RESFILL"):
                return None

            # Other zone formats: source|ticker|zone_name|top_price|bottom_price
            if len(zone_parts) < 5:
                raise ValueError(
                    f"Expected 5 pipe-delimited fields, got {len(zone_parts)}: {tv_alert_message}"
                )

            ticker = normalize_ticker(zone_parts[1])
            zone_name = zone_parts[2]
            try:
                top_price = _clean_price(zone_parts[3])
                bottom_price = _clean_price(zone_parts[4])
            except InvalidOperation as e:
                raise ValueError(f"Invalid price: {e}")
        else:
            # Legacy comma-separated format: source,ticker,zone_name,top_price,bottom_price
            if len(parts) < 5:
                raise ValueError(f"Expected 5 fields, got {len(parts)}")

            source = parts[0]
            ticker = normalize_ticker(parts[1])
            zone_name = parts[2]
            try:
                top_price = _clean_price(parts[3])
                bottom_price = _clean_price(parts[4])
            except InvalidOperation as e:
                raise ValueError(f"Invalid price: {e}")
            tv_alert_message = message

        return BackfillZoneRow(
            created_at=timestamp,
            ticker=ticker,
            name=zone_name,
            top_price=top_price,
            bottom_price=bottom_price,
            source=source,
            tv_alert_message=tv_alert_message,
        )

    elif data_type == "conditions":
        # Format: source,ticker,opinion,overext,mom,vol,price_dev,vol_surge,structure,time_mult,session_pct
        #   [,adx,adx_exhausted,chop,bull_fading,bear_fading]  (optional new fields)
        if len(parts) < 11:
            raise ValueError(f"Expected at least 11 fields, got {len(parts)}")

        source = parts[0]
        ticker = normalize_ticker(parts[1])

        try:
            opinion_score = float(parts[2]) if parts[2] else None
            overextension = float(parts[3]) if parts[3] else None
            momentum_state = parts[4] if parts[4] else None
            volatility_percentile = int(float(parts[5])) if parts[5] else None
            price_deviation = float(parts[6]) if parts[6] else None
            volume_surge = parts[7] == "1"
            price_structure = parts[8] if parts[8] else None
            time_multiplier = float(parts[9]) if parts[9] else None
            session_progress = int(float(parts[10])) if parts[10] else None

            # New fields (v26+): adx, adx_exhausted, choppiness, bull/bear conviction fading
            adx = float(parts[11]) if len(parts) > 11 and parts[11] else None
            adx_exhausted = parts[12] == "1" if len(parts) > 12 and parts[12] else None
            choppiness = float(parts[13]) if len(parts) > 13 and parts[13] else None
            bull_conviction_fading = parts[14] == "1" if len(parts) > 14 and parts[14] else None
            bear_conviction_fading = parts[15] == "1" if len(parts) > 15 and parts[15] else None
        except (ValueError, IndexError) as e:
            raise ValueError(f"Invalid condition value: {e}")

        return BackfillConditionRow(
            created_at=timestamp,
            ticker=ticker,
            opinion_score=opinion_score,
            overextension=overextension,
            momentum_state=momentum_state,
            volatility_percentile=volatility_percentile,
            price_deviation=price_deviation,
            volume_surge=volume_surge,
            price_structure=price_structure,
            time_multiplier=time_multiplier,
            session_progress=session_progress,
            source=source,
            tv_alert_message=message,
            adx=adx,
            adx_exhausted=adx_exhausted,
            choppiness=choppiness,
            bull_conviction_fading=bull_conviction_fading,
            bear_conviction_fading=bear_conviction_fading,
        )

    elif data_type == "level_alerts":
        # New format: source,ticker,level_name,level_price,current_price,distance,proximity_type
        if len(parts) < 7:
            raise ValueError(f"Expected 7 fields, got {len(parts)}")

        source = parts[0]
        ticker = normalize_ticker(parts[1])
        level_name = parts[2]
        try:
            level_price = _clean_price(parts[3])
            current_price = _clean_price(parts[4])
            distance = _clean_price(parts[5])
        except InvalidOperation as e:
            raise ValueError(f"Invalid number: {e}")
        proximity_type = parts[6]

        return {
            "created_at": timestamp,
            "ticker": ticker,
            "source": source,
            "level_name": level_name,
            "level_price": level_price,
            "current_price": current_price,
            "distance": distance,
            "proximity_type": proximity_type,
            "tv_alert_message": message,
        }

    return None


@router.post("/preview", response_model=UploadPreview, summary="Preview CSV Upload")
async def preview_csv_upload(
    file: UploadFile = File(...),
    data_type: Optional[DataType] = None,
) -> UploadPreview:
    """
    Preview CSV file before ingestion.
    Returns first 10 rows and date range without inserting.

    If data_type is not provided:
    - First tries to detect from filename
    - If that fails, uses "auto" mode to detect from source prefix in each row
    """
    content = (await file.read()).decode("utf-8")

    # Auto-detect type from source prefix in each row if not provided
    if not data_type:
        data_type = "auto"

    parsed_rows_by_type, settings, errors = parse_csv_rows(content, data_type)

    # Flatten all rows for preview
    all_rows = []
    for rows in parsed_rows_by_type.values():
        all_rows.extend(rows)

    if not all_rows:
        # Format errors nicely - take first error as the main message
        first_error = errors[0] if errors else "Unknown format"
        raise ValidationError(
            first_error,
            code="NO_VALID_ROWS",
        )

    # Get date range
    timestamps = [r["created_at"] for r in all_rows]
    date_range = {
        "start": min(timestamps).strftime("%Y-%m-%d"),
        "end": max(timestamps).strftime("%Y-%m-%d"),
    }

    # Sample rows for preview (first 10, simplified for display)
    sample_rows = []
    for row in all_rows[:10]:
        # Convert all values to strings for preview display
        sample: dict[str, str] = {k: str(v) for k, v in row.items()}
        sample_rows.append(sample)

    # Report detected types in data_type field
    detected_types = list(parsed_rows_by_type.keys())
    type_summary = data_type if data_type != "auto" else f"auto ({', '.join(detected_types)})"

    return UploadPreview(
        filename=file.filename or "unknown",
        data_type=type_summary,
        total_rows=len(all_rows),
        date_range=date_range,
        sample_rows=sample_rows,
        settings=settings if settings else None,
    )


async def clear_date_range_for_backfill(
    repos: Repositories,
    row_type: str,
    sources: list[str],
    tickers: list[str],
    min_ts: datetime,
    max_ts: datetime,
    zone_names: Optional[list[str]] = None,
) -> int:
    """
    Clear existing records for the given sources, tickers, and date range before backfill.
    Extends to full-day boundaries so the entire day(s) are replaced cleanly.

    IMPORTANT: Both source AND ticker must match for deletion. This allows
    MES and MNQ data to coexist for the same source (e.g., KDL).

    Returns: number of records deleted
    """
    if not tickers:
        return 0

    # Normalize to full-day boundaries — backfill replaces complete days
    start_of_day = min_ts.replace(hour=0, minute=0, second=0, microsecond=0)
    end_of_day = max_ts.replace(hour=23, minute=59, second=59, microsecond=999999)

    # For trade_alerts, use the repository method which handles FK constraints
    if row_type == "trade_alerts":
        if not sources:
            return 0
        return await repos.alerts.delete_trade_alerts_by_source_and_ticker(
            sources, tickers, start_of_day, end_of_day
        )

    # Map row type to table name, date column, and whether it has a source column
    # (table_name, date_col, has_source)
    table_map: dict[str, tuple[str, str, bool]] = {
        "levels": ("levels", "created_at", True),
        "zones": ("zones", "created_at", False),  # zones doesn't have source column
        "conditions": ("conditions", "created_at", True),
        "level_alerts": ("level_alerts", "created_at", True),
    }

    if row_type not in table_map:
        return 0

    table_name, date_col, has_source = table_map[row_type]

    # Build the DELETE query - include source only if table has that column
    if has_source:
        if not sources:
            return 0
        query = f"""
            DELETE FROM {table_name}
            WHERE source = ANY($1)
            AND ticker = ANY($2)
            AND {date_col} >= $3
            AND {date_col} <= $4
        """
        result = await repos.db.execute(query, sources, tickers, start_of_day, end_of_day)
    else:
        # Table doesn't have source column (e.g., zones) — filter by name instead
        if zone_names:
            query = f"""
                DELETE FROM {table_name}
                WHERE ticker = ANY($1)
                AND name = ANY($2)
                AND {date_col} >= $3
                AND {date_col} <= $4
            """
            result = await repos.db.execute(query, tickers, zone_names, start_of_day, end_of_day)
        else:
            query = f"""
                DELETE FROM {table_name}
                WHERE ticker = ANY($1)
                AND {date_col} >= $2
                AND {date_col} <= $3
            """
            result = await repos.db.execute(query, tickers, start_of_day, end_of_day)

    # Parse "DELETE N" result to get count
    if result and result.startswith("DELETE"):
        try:
            return int(result.split()[1])
        except (IndexError, ValueError):
            return 0
    return 0


async def insert_rows_by_type(
    repos: Repositories,
    row_type: str,
    rows: list[BackfillRow],
) -> tuple[int, int, int]:
    """
    Insert rows into the appropriate table based on type.
    Returns: (inserted, skipped_duplicates, skipped_zero_price)

    Trade alerts are stored via AlertService (same code path as live alerts).
    Qualification happens when a backtest is run on the imported data.
    """
    allowed_types = {"trade_alerts", "levels", "zones", "conditions", "level_alerts"}
    if row_type not in allowed_types:
        raise ValueError(f"Unsupported row_type: {row_type}")

    inserted = 0
    skipped_duplicates = 0
    skipped_zero_price = 0

    if row_type == "trade_alerts":
        # Use AlertService - same code path as live alerts (DRY)
        alert_service = TradeAlertService(db_pool=repos.db)
        for trade_row in cast(list[BackfillTradeAlertRow], rows):
            if trade_row["price"] <= 0:
                skipped_zero_price += 1
                continue

            alert_input = TradeAlertRequest(
                ticker=trade_row["ticker"],
                source=trade_row["source"],
                direction=trade_row["direction"],
                price=float(trade_row["price"]),
                message=trade_row["tv_alert_message"],
                timestamp=trade_row["created_at"],
            )
            _alert_id, is_new = await alert_service.store_trade_alert(
                alert_input, publish_event=False
            )

            if is_new:
                inserted += 1
            else:
                skipped_duplicates += 1

    elif row_type == "levels":
        for level_row in cast(list[BackfillLevelRow], rows):
            if level_row["price"] <= 0:
                skipped_zero_price += 1
                continue

            result = await repos.db.execute(
                """
                INSERT INTO levels (created_at, ticker, name, price, source, display_name, tv_alert_message)
                VALUES ($1, $2, $3, $4, $5, $6, $7)
                ON CONFLICT DO NOTHING
                """,
                level_row["created_at"],
                level_row["ticker"],
                level_row["name"],
                level_row["price"],
                level_row["source"],
                level_row["display_name"],
                level_row["tv_alert_message"],
            )
            if "INSERT 0 1" in result:
                inserted += 1
            else:
                skipped_duplicates += 1

    elif row_type == "zones":
        for zone_row in cast(list[BackfillZoneRow], rows):
            if zone_row["source"] in ("FVGFILL", "SUPFILL", "RESFILL"):
                # FVGFILL invalidates a zone rather than inserting one
                await repos.zones.invalidate_zone_by_details(
                    zone_row["ticker"],
                    zone_row["name"],
                    float(zone_row["top_price"]),
                    float(zone_row["bottom_price"]),
                )
                inserted += 1
            else:
                result = await repos.db.execute(
                    """
                    INSERT INTO zones (created_at, ticker, name, top_price, bottom_price, tv_alert_message)
                    VALUES ($1, $2, $3, $4, $5, $6)
                    ON CONFLICT DO NOTHING
                    """,
                    zone_row["created_at"],
                    zone_row["ticker"],
                    zone_row["name"],
                    zone_row["top_price"],
                    zone_row["bottom_price"],
                    zone_row["tv_alert_message"],
                )
                if "INSERT 0 1" in result:
                    inserted += 1
                else:
                    skipped_duplicates += 1

    elif row_type == "conditions":
        # Each row is already a complete conditions record (no pivoting needed)
        for cond_row in cast(list[BackfillConditionRow], rows):
            result = await repos.db.execute(
                """
                INSERT INTO conditions (
                    created_at, ticker, opinion_score, overextension, momentum_state,
                    volatility_percentile, price_deviation, volume_surge, price_structure,
                    time_multiplier, session_progress, source, tv_alert_message,
                    adx, adx_exhausted, choppiness, bull_conviction_fading, bear_conviction_fading
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18)
                ON CONFLICT DO NOTHING
                """,
                cond_row["created_at"],
                cond_row["ticker"],
                cond_row["opinion_score"],
                cond_row["overextension"],
                cond_row["momentum_state"],
                cond_row["volatility_percentile"],
                cond_row["price_deviation"],
                cond_row["volume_surge"],
                cond_row["price_structure"],
                cond_row["time_multiplier"],
                cond_row["session_progress"],
                cond_row["source"],
                cond_row["tv_alert_message"],
                cond_row["adx"],
                cond_row["adx_exhausted"],
                cond_row["choppiness"],
                cond_row["bull_conviction_fading"],
                cond_row["bear_conviction_fading"],
            )
            if "INSERT 0 1" in result:
                inserted += 1
            else:
                skipped_duplicates += 1

    elif row_type == "level_alerts":
        for la_row in cast(list[BackfillLevelAlertRow], rows):
            result = await repos.db.execute(
                """
                INSERT INTO level_alerts (created_at, ticker, source, level_name, level_price,
                                          current_price, distance, proximity_type, tv_alert_message)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                ON CONFLICT DO NOTHING
                """,
                la_row["created_at"],
                la_row["ticker"],
                la_row["source"],
                la_row["level_name"],
                la_row["level_price"],
                la_row["current_price"],
                la_row["distance"],
                la_row["proximity_type"],
                la_row["tv_alert_message"],
            )
            if "INSERT 0 1" in result:
                inserted += 1
            else:
                skipped_duplicates += 1

    return inserted, skipped_duplicates, skipped_zero_price


@router.post("/upload", response_model=UploadResult, summary="Commit CSV Upload")
async def commit_csv_upload(
    file: UploadFile = File(...),
    data_type: Optional[DataType] = None,
    repos: Repositories = Depends(get_repositories),
) -> UploadResult:
    """
    Upload and ingest CSV file.
    Idempotent - duplicates are skipped based on timestamp + ticker + name/source.

    If data_type is not provided:
    - First tries to detect from filename
    - If that fails, uses "auto" mode to detect from source prefix in each row

    Auto mode enables smart routing where each row is routed to its appropriate
    table based on the source prefix (e.g., MAC -> trade_alerts, MA -> levels).
    """
    content = (await file.read()).decode("utf-8")

    # Auto-detect type from source prefix in each row if not provided
    if not data_type:
        data_type = "auto"

    parsed_rows_by_type, settings, parse_errors = parse_csv_rows(content, data_type)

    # Flatten all rows for validation
    all_rows = []
    for rows in parsed_rows_by_type.values():
        all_rows.extend(rows)

    if not all_rows:
        # Format errors nicely - take first error as the main message
        first_error = parse_errors[0] if parse_errors else "Unknown format"
        raise ValidationError(
            first_error,
            code="NO_VALID_ROWS",
        )

    # Delete existing records for the same source(s), ticker(s), and date range before inserting
    # This ensures uploads replace old data rather than accumulating duplicates
    # IMPORTANT: We filter by BOTH source AND ticker so MES and MNQ data can coexist
    total_deleted = 0
    for row_type, rows in parsed_rows_by_type.items():
        if not rows:
            continue

        # Get unique sources, tickers, and date range for this type
        sources: list[str] = [str(s) for s in set(r.get("source") for r in rows if r.get("source"))]
        tickers: list[str] = [str(t) for t in set(r.get("ticker") for r in rows if r.get("ticker"))]
        timestamps = [r["created_at"] for r in rows]
        min_ts = min(timestamps)
        max_ts = max(timestamps)

        # For zones, scope deletion by zone name (demand/supply/support/resistance)
        # so backfilling S/R zones doesn't wipe FVG zones and vice versa
        zone_names: Optional[list[str]] = None
        if row_type == "zones":
            zone_names = [str(n) for n in set(r.get("name") for r in rows if r.get("name"))]

        # Delete existing records for each source+ticker within the date range
        deleted = await clear_date_range_for_backfill(
            repos, row_type, sources, tickers, min_ts, max_ts, zone_names
        )
        total_deleted += deleted

    # Insert rows by type
    total_inserted = 0
    total_skipped_duplicates = 0
    total_skipped_zero_price = 0

    for row_type, rows in parsed_rows_by_type.items():
        ins, dup, zero = await insert_rows_by_type(repos, row_type, rows)
        total_inserted += ins
        total_skipped_duplicates += dup
        total_skipped_zero_price += zero

    # Get date range
    timestamps = [r["created_at"] for r in all_rows]
    date_range = {
        "start": min(timestamps).strftime("%Y-%m-%d"),
        "end": max(timestamps).strftime("%Y-%m-%d"),
    }

    # Invalidate TimeContext cache for affected tickers and dates
    # Historical data is cached - backfill changes it, so invalidate
    affected_tickers: set[str] = set()
    for r in all_rows:
        ticker = r.get("ticker")
        if isinstance(ticker, str):
            affected_tickers.add(ticker)
    affected_dates = set(r["created_at"].date() for r in all_rows)
    for ticker in affected_tickers:
        for d in affected_dates:
            invalidate_cache_for_date(ticker, d)

    # Report detected types in data_type field
    detected_types = list(parsed_rows_by_type.keys())
    type_summary = data_type if data_type != "auto" else f"auto ({', '.join(detected_types)})"

    return UploadResult(
        filename=file.filename or "unknown",
        data_type=type_summary,
        total_rows=len(all_rows),
        replaced=total_deleted,
        inserted=total_inserted,
        skipped_duplicates=total_skipped_duplicates,
        skipped_zero_price=total_skipped_zero_price,
        errors=len(parse_errors),
        date_range=date_range,
    )
