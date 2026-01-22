"""
Alerts Backfill Router

Handles CSV file uploads for historical alert data ingestion.
Supports trade_alerts, levels, zones, and conditions.

Trade alerts are run through TradeAlertQualifier to get actual qualification
scores based on historical levels/zones at the alert's timestamp.

Endpoints:
- POST /alerts/backfill/preview - Preview CSV before committing
- POST /alerts/backfill/upload - Commit CSV upload to database
"""

import csv
import io
import json
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Literal, Optional

import pytz
from fastapi import APIRouter, Depends, File, UploadFile
from pydantic import BaseModel

from services.trading._qualification import TradeAlertQualifier
from repositories import Repositories
from utils.config import load_config
from utils.dependencies import get_repositories
from utils.exceptions import ValidationError
from utils.logger import log_info, log_warning

router = APIRouter(prefix="/alerts/backfill", tags=["Alerts"])

# Type definitions
DataType = Literal["trade_alerts", "levels", "zones", "conditions", "level_alerts", "auto"]

# Source prefix to data type mapping for smart routing
SOURCE_TO_TYPE: dict[str, DataType] = {
    # Trade alerts
    "REV": "trade_alerts",
    "REVM": "trade_alerts",
    "MAC": "trade_alerts",
    # Levels
    "MA": "levels",
    "KDL": "levels",
    "MPL": "levels",
    "RVW": "levels",
    "DVW": "levels",
    # Zones
    "FVG": "zones",
    # Conditions
    "COND": "conditions",
    # Level alerts (proximity alerts)
    "LVLALERT": "level_alerts",
}


class UploadPreview(BaseModel):
    """Preview of CSV data before ingestion"""

    filename: str
    data_type: str
    total_rows: int
    date_range: dict  # {"start": "2024-01-01", "end": "2024-01-31"}
    sample_rows: list  # First 10 parsed rows
    settings: Optional[dict] = None  # Parsed SETTINGS row if present


class UploadResult(BaseModel):
    """Result of CSV ingestion"""

    filename: str
    data_type: str
    total_rows: int
    replaced: int  # Records deleted before insert (same source + date range)
    inserted: int
    skipped_duplicates: int
    skipped_zero_price: int
    errors: int
    date_range: dict


def detect_type_from_source_prefix(message: str) -> Optional[DataType]:
    """
    Detect data type from the source prefix in the first CSV field.

    New format: source,ticker,... where source indicates the data type.
    Returns None if source prefix not recognized.
    """
    if not message or "," not in message:
        return None

    parts = message.split(",")
    if not parts:
        return None

    source = parts[0].strip().upper()
    return SOURCE_TO_TYPE.get(source)


def detect_data_type_from_filename(filename: str) -> Optional[DataType]:
    """
    Detect data type from TradingView Pine Logs filename pattern.
    Format: pine-logs-{INDICATOR_NAME}_{ID}.csv
    """
    base = filename.lower()

    # Match pattern: pine-logs-{NAME}_{DIGITS}.csv
    match = re.match(r"pine-logs-(.+?)_\d+\.csv", base, re.IGNORECASE)
    if not match:
        return None

    indicator_name = match.group(1).strip().lower()

    # Map indicator names to data types
    if "reversal" in indicator_name or indicator_name.startswith("pb "):
        return "trade_alerts"
    elif "fvg" in indicator_name or "zone" in indicator_name:
        return "zones"
    elif "condition" in indicator_name or "market" in indicator_name:
        return "conditions"
    elif "level-alert" in indicator_name or "level_alert" in indicator_name:
        # Level alerts (e.g., "approaching halfback") - must check before levels
        return "level_alerts"
    elif "mpl" in indicator_name or "kdl" in indicator_name or "level" in indicator_name:
        return "levels"

    return None


def parse_csv_rows(content: str, data_type: DataType) -> tuple[dict[str, list], dict, list]:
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

    settings = {}
    data_rows: dict[str, list] = {}
    errors = []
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
                data_rows[row_type].append(parsed)
        except ValueError as e:
            errors.append(f"Row {i}: {e}")

    return data_rows, settings, errors


def parse_row_by_type(row: dict, data_type: DataType) -> Optional[dict]:
    """
    Parse a single row based on data type.

    New format (source prefix first):
    - trade_alerts: source,ticker,direction,price,confidence,signal_type
    - levels: source,ticker,level_name,price,display_name
    - zones: source,ticker,zone_name,top_price,bottom_price
    - conditions: source,ticker,condition_name,value
    - level_alerts: source,ticker,level_name,level_price,current_price,distance,proximity_type
    """
    # Get timestamp from Date column
    try:
        timestamp = datetime.fromisoformat(row["Date"])
    except (KeyError, ValueError) as e:
        raise ValueError(f"Invalid Date: {e}")

    message = row.get("Message", "").strip()
    if not message:
        raise ValueError("Empty Message field")

    parts = [p.strip() for p in message.split(",")]

    if data_type == "trade_alerts":
        # New format: source,ticker,direction,price,confidence,signal_type
        if len(parts) < 6:
            raise ValueError(
                f"Missing source prefix. Expected format: SOURCE,ticker,direction,price,confidence,signal_type. "
                f"Got {len(parts)} fields instead of 6. Update your TradingView indicator to include the source prefix (e.g., REV,SPX,bullish,...)"
            )

        source = parts[0]
        ticker = parts[1].replace("!", "")
        raw_direction = parts[2]
        try:
            price = Decimal(parts[3])
            confidence = int(parts[4])
        except (InvalidOperation, ValueError) as e:
            raise ValueError(f"Invalid number: {e}")

        if raw_direction not in ["bullish", "bearish", "long", "short"]:
            raise ValueError(f"Invalid direction: {raw_direction}")

        # Normalize direction: bullish -> long, bearish -> short
        direction = "long" if raw_direction in ["bullish", "long"] else "short"

        return {
            "created_at": timestamp,
            "ticker": ticker,
            "direction": direction,
            "price": price,
            "confidence": confidence,
            "source": source,
            "tv_alert_message": message,
        }

    elif data_type == "levels":
        # New format: source,ticker,level_name,price,display_name
        if len(parts) < 5:
            raise ValueError(f"Expected 5 fields, got {len(parts)}")

        source = parts[0]
        ticker = parts[1].replace("!", "")
        level_name = parts[2]
        try:
            price = Decimal(parts[3])
        except InvalidOperation as e:
            raise ValueError(f"Invalid price: {e}")
        display_name = parts[4]

        return {
            "created_at": timestamp,
            "ticker": ticker,
            "name": level_name,
            "price": price,
            "display_name": display_name,
            "source": source,
            "tv_alert_message": message,
        }

    elif data_type == "zones":
        # New format: source,ticker,zone_name,top_price,bottom_price
        if len(parts) < 5:
            raise ValueError(f"Expected 5 fields, got {len(parts)}")

        source = parts[0]
        ticker = parts[1].replace("!", "")
        zone_name = parts[2]
        try:
            top_price = Decimal(parts[3])
            bottom_price = Decimal(parts[4])
        except InvalidOperation as e:
            raise ValueError(f"Invalid price: {e}")

        return {
            "created_at": timestamp,
            "ticker": ticker,
            "name": zone_name,
            "top_price": top_price,
            "bottom_price": bottom_price,
            "source": source,
            "tv_alert_message": message,
        }

    elif data_type == "conditions":
        # New format: source,ticker,condition_name,value
        if len(parts) < 4:
            raise ValueError(f"Expected 4 fields, got {len(parts)}")

        source = parts[0]
        ticker = parts[1].replace("!", "")
        condition_name = parts[2]
        value = parts[3]

        return {
            "created_at": timestamp,
            "ticker": ticker,
            "name": condition_name,
            "value": value,
            "source": source,
            "tv_alert_message": message,
        }

    elif data_type == "level_alerts":
        # New format: source,ticker,level_name,level_price,current_price,distance,proximity_type
        if len(parts) < 7:
            raise ValueError(f"Expected 7 fields, got {len(parts)}")

        source = parts[0]
        ticker = parts[1].replace("!", "")
        level_name = parts[2]
        try:
            level_price = Decimal(parts[3])
            current_price = Decimal(parts[4])
            distance = Decimal(parts[5])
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


@router.post("/preview", response_model=UploadPreview, name="Preview CSV Upload")
async def preview_csv_upload(
    file: UploadFile = File(...),
    data_type: Optional[DataType] = None,
):
    """
    Preview CSV file before ingestion.
    Returns first 10 rows and date range without inserting.

    If data_type is not provided:
    - First tries to detect from filename
    - If that fails, uses "auto" mode to detect from source prefix in each row
    """
    content = (await file.read()).decode("utf-8")

    # Auto-detect type if not provided
    if not data_type:
        data_type = detect_data_type_from_filename(file.filename or "")
        if not data_type:
            # Try auto mode - detect from source prefix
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
        sample = {k: str(v) if isinstance(v, (Decimal, datetime)) else v for k, v in row.items()}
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


async def delete_existing_by_source(
    repos: Repositories, row_type: str, sources: list[str], min_ts: datetime, max_ts: datetime
) -> int:
    """
    Delete existing records for the given sources within the date range.
    This ensures uploads replace old data rather than accumulating duplicates.
    Returns: number of records deleted
    """
    if not sources:
        return 0

    # For trade_alerts, use the repository method which handles FK constraints
    if row_type == "trade_alerts":
        return await repos.alerts.delete_trade_alerts_by_source(sources, min_ts, max_ts)

    # Map row type to table name and date column for other types
    table_map = {
        "levels": ("levels", "created_at"),
        "zones": ("zones", "created_at"),
        "conditions": ("conditions", "created_at"),
        "level_alerts": ("level_alerts", "created_at"),
    }

    if row_type not in table_map:
        return 0

    table_name, date_col = table_map[row_type]

    # Extend max_ts to end of day to capture all records for that day
    max_ts_end_of_day = max_ts.replace(hour=23, minute=59, second=59, microsecond=999999)

    # Build the DELETE query with parameterized sources
    query = f"""
        DELETE FROM {table_name}
        WHERE source = ANY($1)
        AND {date_col} >= $2
        AND {date_col} <= $3
    """

    result = await repos.db.execute(query, sources, min_ts, max_ts_end_of_day)

    # Parse "DELETE N" result to get count
    if result and result.startswith("DELETE"):
        try:
            return int(result.split()[1])
        except (IndexError, ValueError):
            return 0
    return 0


async def _get_levels_at_time(db, ticker: str, alert_time: datetime) -> dict[str, dict]:
    """
    Get all levels as a dictionary at a specific timestamp.

    Returns dict mapping level name to {price, display_name, created_at, ticker}.
    For each level name, returns the most recent value before alert_time.
    """
    levels_raw = await db.fetch(
        """
        SELECT DISTINCT ON (name)
            name, price, display_name, created_at
        FROM levels
        WHERE ticker = $1
          AND created_at <= $2
        ORDER BY name, created_at DESC
        """,
        ticker,
        alert_time,
    )

    return {
        row["name"]: {
            "price": float(row["price"]),
            "display_name": row.get("display_name") or row["name"],
            "created_at": row["created_at"],
            "ticker": ticker,
        }
        for row in levels_raw
    }


async def _get_zones_at_time(db, ticker: str, alert_time: datetime) -> list[dict]:
    """
    Get active FVG zones at a specific timestamp.

    A zone is active if:
    - It was created before alert_time
    - It has not been invalidated, OR was invalidated after alert_time
    """
    zones_raw = await db.fetch(
        """
        SELECT
            CASE
                WHEN name = 'demand' THEN 'bullish'
                WHEN name = 'supply' THEN 'bearish'
                ELSE name
            END as direction,
            top_price as top,
            bottom_price as bottom
        FROM zones
        WHERE ticker = $1
          AND created_at <= $2
          AND (invalidated_at IS NULL OR invalidated_at > $2)
        ORDER BY created_at
        """,
        ticker,
        alert_time,
    )

    return [
        {
            "direction": row["direction"],
            "top": float(row["top"]),
            "bottom": float(row["bottom"]),
        }
        for row in zones_raw
    ]


async def _get_conditions_at_time(db, ticker: str, alert_time: datetime) -> dict | None:
    """
    Get market conditions at a specific timestamp.

    Returns the most recent market conditions before alert_time.
    Tries ticker first, then falls back to MES1 for SPX (futures proxy).
    """
    # SPX has no volume data, conditions are reported under MES1 (ES futures proxy)
    tickers_to_try = [ticker]
    if ticker == "SPX":
        tickers_to_try = ["SPX", "MES1"]

    for try_ticker in tickers_to_try:
        conditions_row = await db.fetchrow(
            """
            SELECT
                volatility_percentile,
                opinion_score,
                overextension,
                momentum_state
            FROM market_conditions
            WHERE ticker = $1
              AND created_at <= $2
            ORDER BY created_at DESC
            LIMIT 1
            """,
            try_ticker,
            alert_time,
        )

        if conditions_row:
            return {
                "ticker": try_ticker,
                "volatility_percentile": conditions_row["volatility_percentile"],
                "opinion_score": (
                    float(conditions_row["opinion_score"])
                    if conditions_row["opinion_score"]
                    else None
                ),
                "overextension": (
                    float(conditions_row["overextension"])
                    if conditions_row["overextension"]
                    else None
                ),
                "momentum_state": conditions_row["momentum_state"],
            }

    return None


async def insert_rows_by_type(db, row_type: str, rows: list) -> tuple[int, int, int]:
    """
    Insert rows into the appropriate table based on type.
    Returns: (inserted, skipped_duplicates, skipped_zero_price)

    For trade_alerts, also runs TradeAlertQualifier to get actual qualified scores
    based on historical levels/zones at the alert's timestamp.
    """
    allowed_types = {"trade_alerts", "levels", "zones", "conditions", "level_alerts"}
    if row_type not in allowed_types:
        raise ValueError(f"Unsupported row_type: {row_type}")

    inserted = 0
    skipped_duplicates = 0
    skipped_zero_price = 0

    if row_type == "trade_alerts":
        # Initialize qualifier for running actual qualification
        config = load_config()
        tz = pytz.timezone(config.get("timezone", "America/Los_Angeles"))
        qualifier_config = config.get("trade_alert_qualification", {})
        qualifier = TradeAlertQualifier(qualifier_config, tz)

        for row in rows:
            if row["price"] <= 0:
                skipped_zero_price += 1
                continue

            # Insert trade_alert and get its ID
            alert_row = await db.fetchrow(
                """
                INSERT INTO trade_alerts (created_at, ticker, source, direction, price, tv_alert_message)
                VALUES ($1, $2, $3, $4, $5, $6)
                ON CONFLICT DO NOTHING
                RETURNING id
                """,
                row["created_at"],
                row["ticker"],
                row["source"],
                row["direction"],
                row["price"],
                row["tv_alert_message"],
            )

            if alert_row:
                alert_id = alert_row["id"]
                raw_confidence = row.get("confidence", 0)
                ticker = row["ticker"]
                alert_time = row["created_at"]
                price = float(row["price"])

                # Run actual qualification with historical levels/zones
                qualified_score = raw_confidence
                qualification_details = {"action": "csv_import", "source": "backfill"}

                if raw_confidence and raw_confidence > 0:
                    try:
                        # Load historical levels at the alert's timestamp
                        levels = await _get_levels_at_time(db, ticker, alert_time)
                        zones = await _get_zones_at_time(db, ticker, alert_time)
                        conditions = await _get_conditions_at_time(db, ticker, alert_time)

                        # Run qualification
                        result = qualifier.process(
                            alert={
                                "direction": row["direction"],
                                "confidence": raw_confidence,
                                "price": price,
                            },
                            levels=levels,
                            current_price=price,
                            fvg_zones=zones,
                            market_conditions=conditions,
                            level_ticker=ticker,
                            alert_time=alert_time,
                        )

                        qualified_score = result.confidence
                        qualification_details = {
                            "action": result.action,
                            "source": "backfill",
                            "qualification_trace": result.qualification_trace,
                            "confluence_count": result.confluence_count,
                        }
                        log_info(
                            f"Qualified {ticker} alert: {raw_confidence}% -> {qualified_score}% "
                            f"(levels: {len(levels)}, zones: {len(zones)})"
                        )
                    except Exception as e:
                        log_warning(f"Failed to qualify alert {alert_id}: {e}")
                        # Fall back to raw confidence if qualification fails
                        qualification_details["error"] = str(e)

                    # Store qualification record
                    await db.execute(
                        """
                        INSERT INTO trade_alert_qualifications
                            (trade_alert_id, raw_score, qualified_score, qualification_details)
                        VALUES ($1, $2, $3, $4)
                        ON CONFLICT (trade_alert_id, COALESCE(backtest_run_id, '00000000-0000-0000-0000-000000000000'::uuid))
                        DO UPDATE SET raw_score = EXCLUDED.raw_score, qualified_score = EXCLUDED.qualified_score,
                                      qualification_details = EXCLUDED.qualification_details
                        """,
                        alert_id,
                        raw_confidence,
                        qualified_score,
                        json.dumps(qualification_details),
                    )
                inserted += 1
            else:
                skipped_duplicates += 1

    elif row_type == "levels":
        for row in rows:
            if row["price"] <= 0:
                skipped_zero_price += 1
                continue

            result = await db.execute(
                """
                INSERT INTO levels (created_at, ticker, name, price, source, display_name, tv_alert_message)
                VALUES ($1, $2, $3, $4, $5, $6, $7)
                ON CONFLICT DO NOTHING
                """,
                row["created_at"],
                row["ticker"],
                row["name"],
                row["price"],
                row["source"],
                row["display_name"],
                row["tv_alert_message"],
            )
            if "INSERT 0 1" in result:
                inserted += 1
            else:
                skipped_duplicates += 1

    elif row_type == "zones":
        for row in rows:
            result = await db.execute(
                """
                INSERT INTO zones (created_at, ticker, name, top_price, bottom_price, source, tv_alert_message)
                VALUES ($1, $2, $3, $4, $5, $6, $7)
                ON CONFLICT DO NOTHING
                """,
                row["created_at"],
                row["ticker"],
                row["name"],
                row["top_price"],
                row["bottom_price"],
                row.get("source", "FVG"),
                row["tv_alert_message"],
            )
            if "INSERT 0 1" in result:
                inserted += 1
            else:
                skipped_duplicates += 1

    elif row_type == "conditions":
        for row in rows:
            result = await db.execute(
                """
                INSERT INTO conditions (created_at, ticker, name, value, source, tv_alert_message)
                VALUES ($1, $2, $3, $4, $5, $6)
                ON CONFLICT DO NOTHING
                """,
                row["created_at"],
                row["ticker"],
                row["name"],
                row["value"],
                row.get("source", "COND"),
                row["tv_alert_message"],
            )
            if "INSERT 0 1" in result:
                inserted += 1
            else:
                skipped_duplicates += 1

    elif row_type == "level_alerts":
        for row in rows:
            result = await db.execute(
                """
                INSERT INTO level_alerts (created_at, ticker, source, level_name, level_price,
                                          current_price, distance, proximity_type, tv_alert_message)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                ON CONFLICT DO NOTHING
                """,
                row["created_at"],
                row["ticker"],
                row["source"],
                row["level_name"],
                row["level_price"],
                row["current_price"],
                row["distance"],
                row["proximity_type"],
                row["tv_alert_message"],
            )
            if "INSERT 0 1" in result:
                inserted += 1
            else:
                skipped_duplicates += 1

    return inserted, skipped_duplicates, skipped_zero_price


@router.post("/upload", response_model=UploadResult, name="Commit CSV Upload")
async def commit_csv_upload(
    file: UploadFile = File(...),
    data_type: Optional[DataType] = None,
    repos: Repositories = Depends(get_repositories),
):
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

    # Auto-detect type if not provided
    if not data_type:
        data_type = detect_data_type_from_filename(file.filename or "")
        if not data_type:
            # Try auto mode - detect from source prefix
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

    # Delete existing records for the same source(s) and date range before inserting
    # This ensures uploads replace old data rather than accumulating duplicates
    total_deleted = 0
    for row_type, rows in parsed_rows_by_type.items():
        if not rows:
            continue

        # Get unique sources and date range for this type
        sources = list(set(r.get("source") for r in rows if r.get("source")))
        timestamps = [r["created_at"] for r in rows]
        min_ts = min(timestamps)
        max_ts = max(timestamps)

        # Delete existing records for each source within the date range
        deleted = await delete_existing_by_source(repos, row_type, sources, min_ts, max_ts)
        total_deleted += deleted

    # Insert rows by type
    total_inserted = 0
    total_skipped_duplicates = 0
    total_skipped_zero_price = 0

    for row_type, rows in parsed_rows_by_type.items():
        ins, dup, zero = await insert_rows_by_type(repos.db, row_type, rows)
        total_inserted += ins
        total_skipped_duplicates += dup
        total_skipped_zero_price += zero

    # Get date range
    timestamps = [r["created_at"] for r in all_rows]
    date_range = {
        "start": min(timestamps).strftime("%Y-%m-%d"),
        "end": max(timestamps).strftime("%Y-%m-%d"),
    }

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
