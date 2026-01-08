"""
Backfill Router

Handles CSV file uploads for historical data ingestion.
Supports trade_alerts, levels, zones, and conditions.
"""

import csv
import io
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Literal, Optional

from fastapi import APIRouter, Depends, File, UploadFile
from pydantic import BaseModel

from utils.dependencies import get_db
from utils.exceptions import ValidationError

router = APIRouter(prefix="/backfill", tags=["Backfill"])

# Type definitions
DataType = Literal["trade_alerts", "levels", "zones", "conditions", "level_alerts"]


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
    inserted: int
    skipped_duplicates: int
    skipped_zero_price: int
    errors: int
    date_range: dict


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


def parse_csv_rows(content: str, data_type: DataType) -> tuple[list, dict, list]:
    """
    Parse CSV content based on data type.
    Returns: (parsed_rows, settings_dict, error_messages)
    """
    reader = csv.DictReader(io.StringIO(content))
    rows = list(reader)

    if not rows:
        raise ValidationError("CSV file is empty", code="EMPTY_CSV")

    settings = {}
    data_rows = []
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
            parsed = parse_row_by_type(row, data_type)
            if parsed:
                data_rows.append(parsed)
        except ValueError as e:
            errors.append(f"Row {i}: {e}")

    return data_rows, settings, errors


def parse_row_by_type(row: dict, data_type: DataType) -> Optional[dict]:
    """Parse a single row based on data type"""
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
        # Format: ticker,direction,price,confidence,signal_type
        if len(parts) < 5:
            raise ValueError(f"Expected 5+ fields, got {len(parts)}")

        try:
            price = Decimal(parts[2])
            confidence = int(parts[3])
        except (InvalidOperation, ValueError) as e:
            raise ValueError(f"Invalid number: {e}")

        if parts[1] not in ["bullish", "bearish"]:
            raise ValueError(f"Invalid direction: {parts[1]}")

        return {
            "created_at": timestamp,
            "ticker": parts[0],
            "direction": parts[1],
            "price": price,
            "confidence": confidence,
            "source": ",".join(parts[4:]),  # signal_type may contain commas
            "tv_alert_message": message,
        }

    elif data_type == "levels":
        # Format: ticker,level_name,price,display_name,source
        if len(parts) < 5:
            raise ValueError(f"Expected 5 fields, got {len(parts)}")

        try:
            price = Decimal(parts[2])
        except InvalidOperation as e:
            raise ValueError(f"Invalid price: {e}")

        return {
            "created_at": timestamp,
            "ticker": parts[0].replace("!", ""),  # MES1! -> MES1
            "name": parts[1],
            "price": price,
            "display_name": parts[3],
            "source": parts[4],
            "tv_alert_message": message,
        }

    elif data_type == "zones":
        # Format: ticker,zone_name,top_price,bottom_price
        if len(parts) < 4:
            raise ValueError(f"Expected 4 fields, got {len(parts)}")

        try:
            top_price = Decimal(parts[2])
            bottom_price = Decimal(parts[3])
        except InvalidOperation as e:
            raise ValueError(f"Invalid price: {e}")

        return {
            "created_at": timestamp,
            "ticker": parts[0].replace("!", ""),
            "name": parts[1],
            "top_price": top_price,
            "bottom_price": bottom_price,
            "tv_alert_message": message,
        }

    elif data_type == "conditions":
        # Format: ticker,condition_name,value
        if len(parts) < 3:
            raise ValueError(f"Expected 3 fields, got {len(parts)}")

        return {
            "created_at": timestamp,
            "ticker": parts[0].replace("!", ""),
            "name": parts[1],
            "value": parts[2],
            "tv_alert_message": message,
        }

    elif data_type == "level_alerts":
        # Format: ticker,source,level_name,level_price,current_price,distance,proximity_type
        if len(parts) < 7:
            raise ValueError(f"Expected 7 fields, got {len(parts)}")

        try:
            level_price = Decimal(parts[3])
            current_price = Decimal(parts[4])
            distance = Decimal(parts[5])
        except InvalidOperation as e:
            raise ValueError(f"Invalid number: {e}")

        return {
            "created_at": timestamp,
            "ticker": parts[0].replace("!", ""),
            "source": parts[1],
            "level_name": parts[2],
            "level_price": level_price,
            "current_price": current_price,
            "distance": distance,
            "proximity_type": parts[6],
            "tv_alert_message": message,
        }

    return None


@router.post("/preview", response_model=UploadPreview)
async def preview_upload(
    file: UploadFile = File(...),
    data_type: Optional[DataType] = None,
):
    """
    Preview CSV file before ingestion.
    Returns first 10 rows and date range without inserting.
    """
    content = (await file.read()).decode("utf-8")

    # Auto-detect type if not provided
    if not data_type:
        data_type = detect_data_type_from_filename(file.filename or "")
        if not data_type:
            raise ValidationError(
                "Could not detect data type from filename. Please specify data_type parameter.",
                code="UNKNOWN_DATA_TYPE",
            )

    parsed_rows, settings, errors = parse_csv_rows(content, data_type)

    if not parsed_rows:
        raise ValidationError(
            f"No valid data rows found. Errors: {errors[:5]}",
            code="NO_VALID_ROWS",
        )

    # Get date range
    timestamps = [r["created_at"] for r in parsed_rows]
    date_range = {
        "start": min(timestamps).strftime("%Y-%m-%d"),
        "end": max(timestamps).strftime("%Y-%m-%d"),
    }

    # Sample rows for preview (first 10, simplified for display)
    sample_rows = []
    for row in parsed_rows[:10]:
        sample = {k: str(v) if isinstance(v, (Decimal, datetime)) else v for k, v in row.items()}
        sample_rows.append(sample)

    return UploadPreview(
        filename=file.filename or "unknown",
        data_type=data_type,
        total_rows=len(parsed_rows),
        date_range=date_range,
        sample_rows=sample_rows,
        settings=settings if settings else None,
    )


@router.post("/upload", response_model=UploadResult)
async def upload_csv(
    file: UploadFile = File(...),
    data_type: Optional[DataType] = None,
    db=Depends(get_db),
):
    """
    Upload and ingest CSV file.
    Idempotent - duplicates are skipped based on timestamp + ticker + name/source.
    """
    content = (await file.read()).decode("utf-8")

    # Auto-detect type if not provided
    if not data_type:
        data_type = detect_data_type_from_filename(file.filename or "")
        if not data_type:
            raise ValidationError(
                "Could not detect data type from filename. Please specify data_type parameter.",
                code="UNKNOWN_DATA_TYPE",
            )

    parsed_rows, settings, parse_errors = parse_csv_rows(content, data_type)

    if not parsed_rows:
        raise ValidationError(
            f"No valid data rows found. Errors: {parse_errors[:5]}",
            code="NO_VALID_ROWS",
        )

    # Insert based on type
    inserted = 0
    skipped_duplicates = 0
    skipped_zero_price = 0
    insert_errors = len(parse_errors)

    if data_type == "trade_alerts":
        for row in parsed_rows:
            # Skip zero-price entries
            if row["price"] <= 0:
                skipped_zero_price += 1
                continue

            result = await db.execute(
                """
                INSERT INTO trade_alerts (created_at, ticker, source, direction, price, tv_alert_message)
                VALUES ($1, $2, $3, $4, $5, $6)
                ON CONFLICT DO NOTHING
                """,
                row["created_at"],
                row["ticker"],
                row["source"],
                row["direction"],
                row["price"],
                row["tv_alert_message"],
            )
            if "INSERT 0 1" in result:
                inserted += 1
            else:
                skipped_duplicates += 1

    elif data_type == "levels":
        for row in parsed_rows:
            # Skip zero-price entries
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

    elif data_type == "zones":
        for row in parsed_rows:
            result = await db.execute(
                """
                INSERT INTO zones (created_at, ticker, name, top_price, bottom_price, tv_alert_message)
                VALUES ($1, $2, $3, $4, $5, $6)
                ON CONFLICT DO NOTHING
                """,
                row["created_at"],
                row["ticker"],
                row["name"],
                row["top_price"],
                row["bottom_price"],
                row["tv_alert_message"],
            )
            if "INSERT 0 1" in result:
                inserted += 1
            else:
                skipped_duplicates += 1

    elif data_type == "conditions":
        for row in parsed_rows:
            result = await db.execute(
                """
                INSERT INTO conditions (created_at, ticker, name, value, tv_alert_message)
                VALUES ($1, $2, $3, $4, $5)
                ON CONFLICT DO NOTHING
                """,
                row["created_at"],
                row["ticker"],
                row["name"],
                row["value"],
                row["tv_alert_message"],
            )
            if "INSERT 0 1" in result:
                inserted += 1
            else:
                skipped_duplicates += 1

    elif data_type == "level_alerts":
        for row in parsed_rows:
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

    # Get date range
    timestamps = [r["created_at"] for r in parsed_rows]
    date_range = {
        "start": min(timestamps).strftime("%Y-%m-%d"),
        "end": max(timestamps).strftime("%Y-%m-%d"),
    }

    return UploadResult(
        filename=file.filename or "unknown",
        data_type=data_type,
        total_rows=len(parsed_rows),
        inserted=inserted,
        skipped_duplicates=skipped_duplicates,
        skipped_zero_price=skipped_zero_price,
        errors=insert_errors,
        date_range=date_range,
    )
