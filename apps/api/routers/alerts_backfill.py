"""
Alerts Backfill Router

Handles CSV file uploads for historical alert data ingestion.
Supports trade_alerts, levels, zones, level_alerts, and gaps.

Trade alerts are stored as-is without qualification. Qualification happens
when a backtest is run on the imported data.

Endpoints:
- POST /alerts/backfill/preview - Preview CSV before committing
- POST /alerts/backfill/upload - Commit CSV upload to database
"""

import bisect
import csv
import io
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Literal, Optional, cast
from uuid import UUID

from fastapi import APIRouter, Depends, File, UploadFile
from pydantic import BaseModel

from constants.alert_sources import TRADE_ALERT_SOURCES
from constants.levels import LEVEL_SOURCES
from constants.market import PT_TZ
from context import invalidate_cache_for_date
from domain.types import (
    BackfillGapRow,
    BackfillLevelAlertRow,
    BackfillLevelRow,
    BackfillRow,
    BackfillTradeAlertRow,
    BackfillZoneRow,
    ParsedLevelsAlertDict,
    ParsedSingleLevelAlertDict,
)
from repositories import Repositories
from repositories.levels import CoverageProbe
from services.alerts._parser import (
    _detect_tvid,
    parse_context_alert,
    parse_trade_alert,
)
from utils.dependencies import get_repositories
from utils.exceptions import ValidationError
from utils.instruments import gap_fill_tolerance
from services.trading._level_tiers import distance_multiplier_for_ticker
from services.trading._zone_health_tracker import (
    _BAR_INTERVAL,
    _DEFAULT_ESTABLISHMENT_BUFFER,
    _ZONE_HEALTH_DEPTH_BASELINE,
)
from utils.logger import log_info, log_warning
from utils.ticker import normalize_ticker
from utils.time import to_pt, trading_date_for

if TYPE_CHECKING:
    from services.price_fetch_service import PriceFetchService

# Zones before this date are dropped during CSV backfill — no price data exists to compute health
ZONE_BACKFILL_CUTOFF = datetime(2025, 1, 1, tzinfo=timezone.utc)

# Zone fill sources that invalidate rather than create zones
_ZONE_FILL_SOURCES = ("FVGFILL", "SUPFILL", "RESFILL")

# Rows per batched level INSERT. A 10,000-line RVW export fans out to 180,000 rows
# (18 names per line); one round trip each ran ~3 minutes and timed out the proxy.
_LEVEL_INSERT_CHUNK = 5000

router = APIRouter(prefix="/alerts/backfill", tags=["Alerts"])


def _price_fetch_service_for(post_step: str) -> Optional["PriceFetchService"]:
    """The post-steps replay history, so every price comparison crosses frames: what they
    hold is TV back-adjusted, what `prices` stores is raw contract. Without the offset map
    a replay spanning a rollover invents crossings and kills healthy zones (the June 2026
    MES roll is 64.5 points). Skipping is recoverable; guessing is not.
    """
    from services.price_fetch_service import get_price_fetch_service

    pfs = get_price_fetch_service()
    if pfs is None:
        log_warning(f"{post_step} post-step skipped: PriceFetchService not initialized")
    return pfs


async def _backfill_zone_health(repos: Repositories, tickers: set[str]) -> tuple[int, int]:
    """Replay price data against active pristine zones to compute health.

    Post-step after zone CSV ingestion, the counterpart to _backfill_gap_fills.
    Returns (updated_count, killed_count).
    """
    pfs = _price_fetch_service_for("Zone health")
    if pfs is None:
        return 0, 0

    total_updated = 0
    total_killed = 0

    for ticker in tickers:
        # Fetch active pristine zones for this ticker
        zones_raw = await repos.zones.get_pristine_zones(ticker)
        if not zones_raw:
            continue

        earliest_created = min(z["created_at"] for z in zones_raw)

        # Continuous frame: zone boundaries came from TV back-adjusted prices.
        price_tuples = await pfs.get_continuous_prices_from(ticker, earliest_created)
        if not price_tuples:
            log_info(
                f"Zone health backfill: no prices for {ticker}, skipping {len(zones_raw)} zones"
            )
            continue

        # Resample to 5-minute OHLC bars (not just close)
        # Using only close missed fast traversals where price spiked through
        # a zone boundary on a wick but closed back inside.
        bars_ohlc: dict[int, list[float]] = {}  # bucket → [open, high, low, close]
        for ts, price in price_tuples:
            epoch = int(ts.timestamp())
            bucket = epoch - (epoch % _BAR_INTERVAL)
            if bucket not in bars_ohlc:
                bars_ohlc[bucket] = [price, price, price, price]
            else:
                bar = bars_ohlc[bucket]
                bar[1] = max(bar[1], price)  # high
                bar[2] = min(bar[2], price)  # low
                bar[3] = price  # close
        sorted_bars = sorted(bars_ohlc.items())
        bar_buckets = [b for b, _ in sorted_bars]

        log_info(
            f"Zone health backfill: {ticker} — {len(zones_raw)} zones, "
            f"{len(price_tuples)} prices → {len(sorted_bars)} 5m bars"
        )

        baseline = _ZONE_HEALTH_DEPTH_BASELINE * distance_multiplier_for_ticker(ticker)
        buffer = _DEFAULT_ESTABLISHMENT_BUFFER

        health_updates: list[tuple[float, int]] = []
        kill_ids: list[int] = []

        for z in zones_raw:
            top = float(z["top_price"])
            bottom = float(z["bottom_price"])
            depth = top - bottom
            if depth <= 0:
                continue

            starting_hp = min((depth / baseline) * 100, 200)
            current_hp = starting_hp
            direction = z["name"]

            zone_epoch = int(z["created_at"].timestamp())
            zone_bucket = zone_epoch - (zone_epoch % _BAR_INTERVAL)
            start_idx = bisect.bisect_left(bar_buckets, zone_bucket)

            killed = False
            for _bucket, ohlc in sorted_bars[start_idx:]:
                bar_high = ohlc[1]
                bar_low = ohlc[2]
                bar_close = ohlc[3]

                # Fast traversal check using high/low (matches TV indicator logic)
                if direction in ("supply", "resistance"):
                    if bar_high > top + buffer:
                        current_hp = 0.0
                        killed = True
                        break
                else:
                    if bar_low < bottom - buffer:
                        current_hp = 0.0
                        killed = True
                        break

                # Bar damage if close is inside zone
                if bottom <= bar_close <= top:
                    dist_from_top = top - bar_close
                    dist_from_bottom = bar_close - bottom
                    penetration = min(dist_from_top, dist_from_bottom)
                    damage = (penetration / depth) * 100
                    current_hp = max(0.0, current_hp - damage)
                    if current_hp <= 0:
                        killed = True
                        break

            health = max(0.0, current_hp / starting_hp) if starting_hp > 0 else 1.0
            if killed or health <= 0:
                kill_ids.append(z["id"])
            elif health < 1.0:
                health_updates.append((round(health, 4), z["id"]))

        # Apply updates
        if health_updates:
            await repos.zones.update_zone_health_batch(health_updates)
            total_updated += len(health_updates)

        if kill_ids:
            await repos.zones.kill_zones(kill_ids)
            total_killed += len(kill_ids)

        log_info(
            f"Zone health backfill: {ticker} — {len(kill_ids)} killed, "
            f"{len(health_updates)} degraded, "
            f"{len(zones_raw) - len(kill_ids) - len(health_updates)} unchanged"
        )

    return total_updated, total_killed


async def _backfill_gap_fills(
    repos: Repositories, tickers: set[str], start: datetime
) -> tuple[int, int]:
    """Resolve `filled_at` on backfilled gaps by replaying prices. Returns (filled, open).

    Post-step after gap ingestion, the counterpart to _backfill_zone_health. Without it
    every backfilled gap reads as open forever — a phantom magnet for the assessment
    skill and for TimeContext-fed backtests.

    Mirrors the live mechanism: GapFillSubscriber stamps a gap when price comes within
    `gap_fill_tolerance` of fill_price. Nothing retires an unfilled gap — it stays open
    until price gets there — so each gap is searched forward without an end bound rather
    than being cut off at the next session's gap.

    `contract_ticker` pins the frame in SQL, so an unbounded search cannot run past a
    rollover and test a back-adjusted threshold against the next contract's prices. The
    flip side: a gap still open when its contract rolls off is never resolved here and
    stays open. A gap that survives a whole contract is a permanent gap in practice.

    Unlike live, this crosses frames: `fill_price` is TV back-adjusted while `prices` is
    raw contract. Live gets away without it because the front contract's offset is 0; a
    replay of past sessions does not. The crossing has to happen in SQL (find the first
    tick over a window, not pull every tick into Python), so it pushes the target DOWN
    into the raw frame via `to_contract_frame` rather than lifting ticks UP the way
    `_backfill_zone_health` does.
    """
    pfs = _price_fetch_service_for("Gap fill")
    if pfs is None:
        return 0, 0

    total_filled = 0
    total_open = 0

    for ticker in sorted(tickers):
        gaps = await repos.alerts.get_gaps_from(ticker, start)
        updates: list[tuple[datetime, UUID]] = []

        tolerance = Decimal(str(gap_fill_tolerance(ticker)))

        for gap in gaps:
            if gap["filled_at"] is not None:
                continue

            # An 'up' gap fills on a fall TO the level, so the band sits above it.
            target = gap["fill_price"] + tolerance
            if gap["direction"] != "up":
                target = gap["fill_price"] - tolerance

            threshold, contract = await pfs.to_contract_frame(
                ticker, to_pt(gap["created_at"]).date(), target
            )
            crossed = await repos.prices.find_first_price_cross(
                ticker,
                contract,
                gap["created_at"],
                None,
                gap["direction"],
                threshold,
            )

            if crossed is not None:
                updates.append((crossed, gap["id"]))
            else:
                total_open += 1

        total_filled += await repos.alerts.mark_gaps_filled(updates)

    return total_filled, total_open


def _clean_price(raw: str) -> Decimal:
    """Parse a price string, stripping currency formatting ($, commas)."""
    return Decimal(raw.replace("$", "").replace(",", ""))


def _parse_csv_timestamp(raw: str) -> datetime:
    """Parse Pine's leading ISO timestamp, which is naive PT.

    Every CSV row must go through here. A path that leaves the timestamp naive
    produces rows that cannot be compared against the aware ones (min/max over the
    mixed set raises TypeError), and asyncpg would fall back to the OS timezone,
    which differs between the dev Mac and Linode.
    """
    ts = datetime.fromisoformat(raw.strip())
    return PT_TZ.localize(ts) if ts.tzinfo is None else ts


# Type definitions
DataType = Literal["trade_alerts", "levels", "zones", "level_alerts", "auto"]

# Source prefix to data type mapping for smart (auto-detect) backfill routing.
# The trade-alert and level halves are DERIVED from their canonical registries so
# they can't drift — a source added there routes here automatically. An unmapped
# source skips the row with an "Unknown source prefix" error (see
# parse_csv_rows), so a stale hand-list silently dropped rows in auto mode.
SOURCE_TO_TYPE: dict[str, DataType] = {
    **{source: "trade_alerts" for source in TRADE_ALERT_SOURCES},
    **{source: "levels" for source in LEVEL_SOURCES},
    # Zones
    "FVGNEW": "zones",
    "FVGFILL": "zones",
    "SUP": "zones",
    "RES": "zones",
    "SUPFILL": "zones",
    "RESFILL": "zones",
    # Level alerts (proximity alerts)
    "LVLALERT": "level_alerts",
}


class CoveragePreview(BaseModel):  # type: ignore[explicit-any]  # Pydantic BaseModel
    """What a level CSV would do to data already on file, per (ticker, source, name).

    A backfill that inserts 280 rows into a range already holding 21,535 live rows
    at 12x the density is destroying data, not repairing it. That has to be visible
    before the upload, not inferrable from a bare `replaced` count afterwards.
    """

    ticker: str
    source: str
    name: str
    csv_rows: int
    csv_median_spacing_s: int
    live_rows_in_range: int
    rows_that_would_insert: int


class UploadPreview(BaseModel):  # type: ignore[explicit-any]  # Pydantic BaseModel
    """Preview of CSV data before ingestion"""

    filename: str
    data_type: str
    total_rows: int
    date_range: dict[str, str]  # {"start": "2024-01-01", "end": "2024-01-31"}
    sample_rows: list[dict[str, str]]  # Stringified preview rows for display
    settings: Optional[dict[str, str]] = None
    coverage: list[CoveragePreview] = []


class UploadResult(BaseModel):  # type: ignore[explicit-any]  # Pydantic BaseModel
    """Result of CSV ingestion"""

    filename: str
    data_type: str
    total_rows: int
    replaced: int  # Rows soft-replaced. Always 0 unless force_replace was set.
    inserted: int
    skipped_already_covered: int  # Rows the live feed already covers (additive mode)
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

            # Skip known non-data rows (debug output from Pine indicators)
            if message.startswith("RTH_DEBUG:"):
                continue

            # Determine row type
            if data_type == "auto":
                row_type = detect_type_from_source_prefix(message)
                if not row_type:
                    errors.append(f"Row {i}: Unknown source prefix, skipping")
                    if len(errors) == 1:
                        log_warning(
                            f"CSV backfill first parse error: Row {i}: Unknown source prefix in: {message[:100]}"
                        )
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
            if len(errors) == 1:
                log_warning(f"CSV backfill first parse error: Row {i}: {e}")

    # Extract gap records from KDL rows (gap fields span multiple CSV rows)
    gap_rows = _extract_gap_rows(rows[start_idx:])
    if gap_rows:
        data_rows["gaps"] = list(gap_rows)  # widen type for BackfillRow union

    # Stagger duplicate trade-alert timestamps by microsecond. HTFPVTSWP can
    # legitimately fire multiple sweeps at the same H1 bar (different pivots
    # swept simultaneously, each with its own swept_price). The
    # `idx_trade_alerts_backfill_unique` index keys on
    # (ticker, source, bias, created_at) — colliding rows would crash the
    # insert. Each duplicate gets bumped by 1µs from the previous one so
    # both sweeps survive as distinct alerts (each spawns its own HTFMR
    # setup at its own swept_price).
    _stagger_duplicate_trade_alert_timestamps(data_rows.get("trade_alerts", []))

    return data_rows, settings, errors


def _stagger_duplicate_trade_alert_timestamps(rows: list[BackfillRow]) -> None:
    """In-place stagger duplicate (ticker, source, bias, created_at) keys.

    The unique index that backs the trade_alerts backfill insert spans those
    four columns. Indicators that can fire multiple alerts at the same bar
    (notably HTFPVTSWP) produce CSV rows with identical keys; we bump each
    duplicate by 1µs from the previous so all rows survive.
    """
    last_ts_by_key: dict[tuple[str, str, str], datetime] = {}
    for row in rows:
        # Defensive: type narrow to BackfillTradeAlertRow shape (dict-ish)
        if not isinstance(row, dict):
            continue
        ticker = row.get("ticker")
        source = row.get("source")
        bias = row.get("direction")
        ts = row.get("created_at")
        if (
            not isinstance(ticker, str)
            or not isinstance(source, str)
            or not isinstance(bias, str)
            or not isinstance(ts, datetime)
        ):
            continue
        key = (ticker, source, bias)
        prev = last_ts_by_key.get(key)
        if prev is not None and ts <= prev:
            ts = prev + timedelta(microseconds=1)
            row["created_at"] = ts
        last_ts_by_key[key] = ts


def _extract_gap_rows(raw_rows: list[dict[str, str]]) -> list[BackfillGapRow]:
    """Extract gap records from KDL CSV rows.

    The KDL payload carries gap, gapfill and gapdir as three key:value fields on
    the same batched line, so one line yields at most one gap record. A gap needs
    all three to be actionable; a line carrying only some of them is not a gap.
    """
    result: list[BackfillGapRow] = []
    seen: set[tuple[datetime, str]] = set()

    for row in raw_rows:
        message = row.get("Message", "").strip()
        if not message:
            continue
        _, _, remainder = message.partition(",")
        remainder = remainder.strip()

        # Only the handful of KDL lines that actually carry a gap are worth parsing —
        # parse_row_by_type already parsed every other line for its levels.
        if not remainder.upper().startswith("KDL|") or "gapdir:" not in remainder:
            continue

        try:
            timestamp = _parse_csv_timestamp(message.partition(",")[0])
        except ValueError:
            continue

        parsed = parse_context_alert(remainder)
        if not parsed or parsed.get("type") != "levels":
            continue

        gap = cast(ParsedLevelsAlertDict, parsed).get("gap") or {}
        if not all(k in gap for k in ("distance", "fill_price", "direction")):
            continue

        ticker = normalize_ticker(str(parsed["ticker"]))
        key = (timestamp, ticker)
        if key in seen:
            continue
        seen.add(key)

        result.append(
            {
                "created_at": timestamp,
                "ticker": ticker,
                "source": "KDL",
                "distance": Decimal(str(gap["distance"])),
                "direction": gap["direction"],
                "fill_price": Decimal(str(gap["fill_price"])),
                "tv_alert_message": remainder,
            }
        )

    return result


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
    - level_alerts: timestamp,source,ticker,level_name,level_price,current_price,distance,proximity_type

    The timestamp is the bar CLOSE time (when the alert was confirmed), embedded by Pine Script.
    """
    message = row.get("Message", "").strip()
    if not message:
        raise ValueError("Empty Message field")

    # Split the leading timestamp from the payload on the FIRST comma only.
    # The payload is pipe-delimited; FVGREV/FVGCBO carry a trailing JSON blob
    # whose internal commas must not be mistaken for field separators. A naive
    # split(",") shreds that blob and forces the pipe-format branch to miss.
    # Legacy comma-delimited payloads (no pipes) are still comma-split below.
    ts_str, _, remainder = message.partition(",")

    try:
        timestamp = _parse_csv_timestamp(ts_str)
    except (ValueError, IndexError):
        raise ValueError(
            f"Missing or invalid timestamp in first field. Expected ISO format (e.g., 2026-01-22T06:35:00). "
            f"Got: '{ts_str}'. Update your TradingView indicator to include timestamp."
        )

    if "|" in remainder:
        parts = [remainder.strip()]
    else:
        parts = [p.strip() for p in remainder.split(",")] if remainder else []

    if data_type == "trade_alerts":
        parsed = None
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
            "metadata": parsed.get("metadata") if parsed else None,
            "alert_tvid": parsed.get("alert_tvid") if parsed else None,
            "zone_tvid": parsed.get("zone_tvid") if parsed else None,
        }
        return result

    elif data_type == "levels":
        # The CSV carries the exact webhook payload, so backfill and live share one
        # parser. That is what lets a single batched RVW line yield all 18 names
        # (centerlines, +1σ bands, and the −1σ bands the parser mirrors) instead of
        # the 5 centerlines a per-level CSV format could afford under TV's 10K-row
        # Pine Logs cap. It also removes the name-canonicalization drift that made
        # backfill rows land under different names than the live rows they replaced.
        if len(parts) != 1 or "|" not in parts[0]:
            raise ValueError(
                f"Expected a pipe-delimited webhook payload after the timestamp, got: {remainder[:80]}"
            )

        tv_alert_message = parts[0]
        parsed_ctx = parse_context_alert(tv_alert_message)
        if not parsed_ctx:
            raise ValueError(f"Failed to parse level alert: {tv_alert_message[:100]}")

        ticker = normalize_ticker(str(parsed_ctx["ticker"]))
        source = str(parsed_ctx.get("source", ""))

        if parsed_ctx["type"] == "level":
            single = cast(ParsedSingleLevelAlertDict, parsed_ctx)
            return {
                "created_at": timestamp,
                "ticker": ticker,
                "name": single["name"],
                "price": _clean_price(str(single["price"])),
                "display_name": single["display_name"],
                "source": source,
                "tv_alert_message": tv_alert_message,
            }

        if parsed_ctx["type"] != "levels":
            raise ValueError(f"Not a level alert: {tv_alert_message[:100]}")

        # `gap`/`gapdir` never reach `levels` — the parser routes them to gap metadata,
        # which _extract_gap_rows picks up. `gap_fill` IS a level, exactly as live stores it.
        batch = cast(ParsedLevelsAlertDict, parsed_ctx)
        level_rows: list[BackfillRow] = []
        for level_name, entry in batch.get("levels", {}).items():
            level_rows.append(
                {
                    "created_at": timestamp,
                    "ticker": ticker,
                    "name": level_name,
                    "price": _clean_price(str(entry["price"])),
                    "display_name": entry["display_name"] or level_name,
                    "source": source,
                    "tv_alert_message": tv_alert_message,
                }
            )
        return level_rows or None

    elif data_type == "zones":
        # Check for pipe-delimited format (new unified format from TradingView)
        if len(parts) == 1 and "|" in parts[0]:
            tv_alert_message = parts[0]
            zone_parts = tv_alert_message.split("|")
            source = zone_parts[0].upper()
            # Detect and strip optional TVID (6-digit field after source)
            _tvid, data_parts = _detect_tvid(zone_parts)

            # Apply date cutoff for FVG zones (no price data before 2025)
            ts_aware = timestamp if timestamp.tzinfo else timestamp.replace(tzinfo=timezone.utc)

            # FVGNEW/FVGFILL: FVG zone creation and invalidation
            # Format: FVGNEW|(TVID)|ticker|demand|top|bottom
            if source in ("FVGNEW", "FVGFILL"):
                if ts_aware < ZONE_BACKFILL_CUTOFF:
                    return None
                if len(data_parts) < 4:
                    raise ValueError(f"{source} needs ticker|zone|top|bottom: {tv_alert_message}")
                ticker = normalize_ticker(data_parts[0])
                zone_name = data_parts[1].lower()  # demand or supply
                try:
                    top_price = _clean_price(data_parts[2])
                    bottom_price = _clean_price(data_parts[3])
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
                    tvid=_tvid if _tvid != "000000" else None,
                )

            # SUP/RES/SUPFILL/RESFILL: S/R zone creation and invalidation
            # Format: SUP|(TVID)|ticker|top|bottom or SUPFILL|(TVID)|ticker|top|bottom
            if source in ("SUP", "RES", "SUPFILL", "RESFILL"):
                if ts_aware < ZONE_BACKFILL_CUTOFF:
                    return None
                if len(data_parts) < 3:
                    raise ValueError(f"{source} needs ticker|top|bottom: {tv_alert_message}")
                ticker = normalize_ticker(data_parts[0])
                zone_name = "support" if source in ("SUP", "SUPFILL") else "resistance"
                try:
                    top_price = _clean_price(data_parts[1])
                    bottom_price = _clean_price(data_parts[2])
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
                    tvid=_tvid if _tvid != "000000" else None,
                )

            # Skip non-zone sources (e.g., FVGREV trade alerts mixed in zone CSV)
            return None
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
            tvid=None,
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
    repos: Repositories = Depends(get_repositories),
) -> UploadPreview:
    """
    Preview CSV file before ingestion.
    Returns first 10 rows, date range, and — for level CSVs — a per-series
    comparison against the live data already on file, without inserting.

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

    coverage: list[CoveragePreview] = []
    if parsed_rows_by_type.get("levels"):
        coverage = await build_coverage_preview(
            repos, cast(list[BackfillLevelRow], parsed_rows_by_type["levels"])
        )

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
        coverage=coverage,
    )


# A CSV row that lands within half its own bar spacing of an existing live row would
# bury denser data under coarser. The floor keeps a same-cadence re-export from being
# swallowed by clock jitter (live lands on :02s, CSV on :00s); the ceiling stops a
# once-a-day CSV row from claiming to cover an entire trading session.
_COVERAGE_TOLERANCE_FLOOR = timedelta(seconds=60)
_COVERAGE_TOLERANCE_CEILING = timedelta(hours=2)


def _median_spacing(timestamps: list[datetime]) -> timedelta:
    """Median interval between consecutive timestamps. Degenerate input → the floor."""
    if len(timestamps) < 2:
        return _COVERAGE_TOLERANCE_FLOOR * 2
    ordered = sorted(timestamps)
    deltas = sorted((b - a).total_seconds() for a, b in zip(ordered, ordered[1:], strict=False))
    return timedelta(seconds=deltas[len(deltas) // 2])


def _coverage_tolerance(timestamps: list[datetime]) -> timedelta:
    half = _median_spacing(timestamps) / 2
    return max(_COVERAGE_TOLERANCE_FLOOR, min(half, _COVERAGE_TOLERANCE_CEILING))


def _group_levels_by_series(
    rows: list[BackfillLevelRow],
) -> dict[tuple[str, str, str], list[tuple[int, datetime]]]:
    """Bucket level rows into (ticker, source, name) series, keeping CSV row indices."""
    series: dict[tuple[str, str, str], list[tuple[int, datetime]]] = {}
    for idx, row in enumerate(rows):
        key = (str(row["ticker"]), str(row["source"]), str(row["name"]))
        series.setdefault(key, []).append((idx, row["created_at"]))
    return series


def _build_coverage_probes(
    series: dict[tuple[str, str, str], list[tuple[int, datetime]]],
) -> list[CoverageProbe]:
    """One probe per CSV row, each stamped with its own series' tolerance."""
    probes: list[CoverageProbe] = []
    for (ticker, source, name), items in series.items():
        tolerance_s = _coverage_tolerance([ts for _, ts in items]).total_seconds()
        probes.extend(
            CoverageProbe(idx, ticker, source, name, ts, tolerance_s) for idx, ts in items
        )
    return probes


async def drop_rows_already_covered(
    repos: Repositories,
    rows: list[BackfillLevelRow],
) -> tuple[list[BackfillLevelRow], int]:
    """Keep only the level rows that fall in a hole. Returns (kept, skipped_count).

    This is what makes a backfill additive: it fills gaps in the live feed and
    yields everywhere the live feed already spoke. Tolerance is derived per series
    from the CSV's own cadence, so a thinned export (10m, or once-a-day) correctly
    recognises the denser 5m live rows it would otherwise displace.
    """
    probes = _build_coverage_probes(_group_levels_by_series(rows))
    drop = await repos.levels.find_rows_covered_by_live_data(probes)
    if not drop:
        return rows, 0
    kept = [row for idx, row in enumerate(rows) if idx not in drop]
    return kept, len(drop)


async def drop_gaps_already_covered(
    repos: Repositories,
    rows: list[BackfillGapRow],
) -> tuple[list[BackfillGapRow], int]:
    """Keep only the gap rows for sessions the live feed never recorded.

    A gap is once-per-session-per-ticker STATE, not a sampled series: KDL emits one at
    the 06:30 bar and store_gap retires the prior one. So a same-session live row means
    skip outright — the levels tolerance window doesn't apply, and a second gap on a day
    is never legitimate. Without this the CSV's :00.000000 stamp slips past the
    (ticker, created_at) unique index and doubles the day.
    """
    if not rows:
        return rows, 0

    live_sessions: set[tuple[str, date]] = set()
    for ticker in {r["ticker"] for r in rows}:
        earliest = min(r["created_at"] for r in rows if r["ticker"] == ticker)
        for gap in await repos.alerts.get_gaps_from(ticker, earliest):
            live_sessions.add((ticker, trading_date_for(gap["created_at"])))

    kept = [
        r for r in rows if (r["ticker"], trading_date_for(r["created_at"])) not in live_sessions
    ]
    return kept, len(rows) - len(kept)


async def build_coverage_preview(
    repos: Repositories,
    rows: list[BackfillLevelRow],
) -> list[CoveragePreview]:
    """Per-series comparison of the CSV against the live data it would land on."""
    series = _group_levels_by_series(rows)

    # One count query per source, not per name — the preview sits behind the same
    # request timeout the upload does, and a batched payload carries ~18 names.
    counts: dict[tuple[str, str], dict[str, int]] = {}
    for ticker, source in {(t, s) for t, s, _ in series}:
        source_items = [items for (t, s, _), items in series.items() if (t, s) == (ticker, source)]
        stamps = [ts for items in source_items for _, ts in items]
        names = [n for (t, s, n) in series if (t, s) == (ticker, source)]
        counts[(ticker, source)] = await repos.levels.count_live_rows_by_name(
            ticker, source, names, min(stamps), max(stamps)
        )

    # One probe query for every series, then bucket the hits back per series.
    covered_idx = await repos.levels.find_rows_covered_by_live_data(_build_coverage_probes(series))

    preview: list[CoveragePreview] = []
    for (ticker, source, name), items in sorted(series.items()):
        timestamps = [ts for _, ts in items]
        covered = sum(1 for idx, _ in items if idx in covered_idx)
        preview.append(
            CoveragePreview(
                ticker=ticker,
                source=source,
                name=name,
                csv_rows=len(items),
                csv_median_spacing_s=int(_median_spacing(timestamps).total_seconds()),
                live_rows_in_range=counts[(ticker, source)].get(name, 0),
                rows_that_would_insert=len(items) - covered,
            )
        )
    return preview


async def clear_date_range_for_backfill(
    repos: Repositories,
    row_type: str,
    sources: list[str],
    tickers: list[str],
    min_ts: datetime,
    max_ts: datetime,
    backfill_history_id: int,
    zone_names: Optional[list[str]] = None,
    level_names: Optional[list[str]] = None,
) -> int:
    """
    Soft-replace existing records for the given sources, tickers, and date range.
    Marks old rows with replaced_by_backfill_id instead of deleting them,
    preserving FK chains for historical trade viewing.

    Extends to full-day boundaries so the entire day(s) are replaced cleanly.

    IMPORTANT: Both source AND ticker must match. This allows
    MES and MNQ data to coexist for the same source (e.g., KDL).

    Returns: number of records soft-replaced
    """
    if not tickers:
        return 0

    # Normalize to full-day boundaries — backfill replaces complete days.
    # CSV timestamps are naive PT; use day_range_utc for correct UTC boundaries.
    from utils.time import day_range_utc

    start_of_day, _ = day_range_utc(min_ts.date())
    _, end_of_day = day_range_utc(max_ts.date())

    if row_type == "trade_alerts":
        if not sources:
            return 0
        return await repos.alerts.soft_replace_trade_alerts_for_backfill(
            sources, tickers, start_of_day, end_of_day, backfill_history_id
        )

    if row_type == "levels":
        if not sources:
            return 0
        return await repos.levels.soft_replace_by_source_ticker_daterange(
            sources, tickers, start_of_day, end_of_day, backfill_history_id, level_names
        )

    if row_type == "zones":
        return await repos.zones.soft_replace_by_name_ticker_daterange(
            tickers, zone_names or [], start_of_day, end_of_day, backfill_history_id
        )

    if row_type == "level_alerts":
        if not sources:
            return 0
        # level_alerts have no FK dependencies — still use DELETE
        return await repos.alerts.delete_level_alerts_by_source_ticker_daterange(
            sources, tickers, start_of_day, end_of_day
        )

    if row_type == "gaps":
        return await repos.alerts.soft_replace_gaps_for_backfill(
            tickers, start_of_day, end_of_day, backfill_history_id
        )

    return 0


async def insert_rows_by_type(
    repos: Repositories,
    row_type: str,
    rows: list[BackfillRow],
    backfill_history_id: int,
) -> tuple[int, int, int]:
    """
    Insert rows into the appropriate table based on type.
    Returns: (inserted, skipped_duplicates, skipped_zero_price)

    Trade alerts are stored via AlertService (same code path as live alerts).
    Qualification happens when a backtest is run on the imported data.

    backfill_history_id is the FK to the backfill_history row driving this
    batch — required for trade_alerts so the inserted rows are tagged as
    backfill-origin (visible to BT runs filtering on alert_origin).
    """
    allowed_types = {"trade_alerts", "levels", "zones", "level_alerts", "gaps"}
    if row_type not in allowed_types:
        raise ValueError(f"Unsupported row_type: {row_type}")

    inserted = 0
    skipped_duplicates = 0
    skipped_zero_price = 0

    if row_type == "trade_alerts":
        for trade_row in cast(list[BackfillTradeAlertRow], rows):
            if trade_row["price"] <= 0:
                skipped_zero_price += 1
                continue

            raw_metadata = trade_row.get("metadata")
            metadata_json = json.dumps(raw_metadata) if raw_metadata else None

            alert_id = await repos.alerts.insert_backfill_trade_alert(
                created_at=trade_row["created_at"],
                ticker=trade_row["ticker"],
                source=trade_row["source"],
                direction=trade_row["direction"],
                price=Decimal(str(trade_row["price"])),
                tv_alert_message=trade_row["tv_alert_message"],
                backfill_history_id=backfill_history_id,
                metadata=metadata_json,
                alert_tvid=trade_row.get("alert_tvid"),
                zone_tvid=trade_row.get("zone_tvid"),
            )
            if alert_id is not None:
                inserted += 1
            else:
                skipped_duplicates += 1

    elif row_type == "levels":
        priced = [r for r in cast(list[BackfillLevelRow], rows) if r["price"] > 0]
        skipped_zero_price += len(rows) - len(priced)

        for start in range(0, len(priced), _LEVEL_INSERT_CHUNK):
            chunk = priced[start : start + _LEVEL_INSERT_CHUNK]
            chunk_inserted = await repos.levels.insert_backfill_levels(chunk)
            inserted += chunk_inserted
            skipped_duplicates += len(chunk) - chunk_inserted

    elif row_type == "zones":
        for zone_row in cast(list[BackfillZoneRow], rows):
            source = zone_row.get("source", "")

            if source in _ZONE_FILL_SOURCES:
                was_invalidated = await repos.zones.invalidate_zone_by_prices(
                    zone_row["created_at"],
                    zone_row["ticker"],
                    zone_row["name"],
                    zone_row["top_price"],
                    zone_row["bottom_price"],
                )
                if was_invalidated:
                    inserted += 1  # count as "processed"
                continue

            was_inserted = await repos.zones.insert_zone(
                zone_row["created_at"],
                zone_row["ticker"],
                zone_row["name"],
                zone_row["top_price"],
                zone_row["bottom_price"],
                zone_row["tv_alert_message"],
                tvid=zone_row.get("tvid"),
            )
            if was_inserted:
                inserted += 1
            else:
                skipped_duplicates += 1

    elif row_type == "level_alerts":
        for la_row in cast(list[BackfillLevelAlertRow], rows):
            was_inserted = await repos.alerts.insert_backfill_level_alert(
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
            if was_inserted:
                inserted += 1
            else:
                skipped_duplicates += 1

    elif row_type == "gaps":
        for gap_row in cast(list[BackfillGapRow], rows):
            was_inserted = await repos.alerts.insert_backfill_gap(
                gap_row["created_at"],
                gap_row["ticker"],
                gap_row["distance"],
                gap_row["direction"],
                gap_row["fill_price"],
                gap_row["tv_alert_message"],
            )
            if was_inserted:
                inserted += 1
            else:
                skipped_duplicates += 1

    return inserted, skipped_duplicates, skipped_zero_price


@router.post("/upload", response_model=UploadResult, summary="Commit CSV Upload")
async def commit_csv_upload(
    file: UploadFile = File(...),
    data_type: Optional[DataType] = None,
    force_replace: bool = False,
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

    Additive by default: level rows the live feed already covers are skipped, and
    nothing on file is replaced. `force_replace=true` restores the destructive
    behavior for the "the indicator was wrong, re-import this range" case — it
    soft-replaces every matching row across the CSV's full span, which will bury
    dense live data under a thinned export if the CSV overruns the dead window.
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

    # Record backfill history FIRST — we need the IDs for soft-replace.
    # One record per row_type (the soft-replace UPDATE is batched across all tickers/sources).
    from repositories.backfill_history import BackfillHistoryRepository

    backfill_repo = BackfillHistoryRepository(repos.db)
    backfill_ids: dict[str, int] = {}  # row_type → backfill_history_id
    for row_type, rows in parsed_rows_by_type.items():
        if not rows:
            continue
        type_tickers = sorted({str(r["ticker"]) for r in rows if r.get("ticker")})
        type_sources = sorted({str(r.get("source", row_type)) for r in rows if r.get("source")})
        type_timestamps = [r["created_at"] for r in rows]
        min_date = min(type_timestamps).date()
        max_date = max(type_timestamps).date()
        # Record one entry per ticker × source for audit trail
        for t in type_tickers:
            for s in type_sources:
                source_rows = [r for r in rows if r.get("ticker") == t and r.get("source") == s]
                if source_rows:
                    bid = await backfill_repo.record(
                        ticker=t,
                        source=s,
                        data_range_start=min_date,
                        data_range_end=max_date,
                        row_count=len(source_rows),
                        filename=file.filename,
                    )
                    # Use the last recorded ID for this row_type's soft-replace
                    backfill_ids[row_type] = bid
        log_info(
            f"Recorded backfill history: {row_type} for {type_tickers} ({min_date} to {max_date})"
        )

    # Soft-replace existing records for the same source(s), ticker(s), and date range.
    # Old rows are marked with replaced_by_backfill_id, preserving FK chains.
    # We filter by BOTH source AND ticker so MES and MNQ data can coexist.
    # Per-source max_ts would miss orphaned old alerts when a source stops generating
    # (e.g., trend filter suppresses FVGREV but FVGNEW continues). Use global max
    # so absence of a source in the tail still clears stale alerts.
    all_csv_timestamps = [
        r["created_at"] for rows in parsed_rows_by_type.values() for r in rows if "created_at" in r
    ]
    global_max_ts = max(all_csv_timestamps) if all_csv_timestamps else None

    total_replaced = 0
    for row_type, rows in parsed_rows_by_type.items():
        if not rows or not force_replace:
            continue

        # Exclude fill rows from replacement scope — they invalidate zones, not create them
        insert_rows = [r for r in rows if r.get("source") not in _ZONE_FILL_SOURCES]
        if not insert_rows:
            continue  # Only fill rows — skip replacement, insertion handles them

        sources: list[str] = [
            str(s) for s in set(r.get("source") for r in insert_rows if r.get("source"))
        ]
        tickers: list[str] = [
            str(t) for t in set(r.get("ticker") for r in insert_rows if r.get("ticker"))
        ]
        timestamps = [r["created_at"] for r in insert_rows]
        min_ts = min(timestamps)
        max_ts = max(global_max_ts, max(timestamps)) if global_max_ts else max(timestamps)

        # For zones, scope replacement by zone name (demand/supply/support/resistance)
        # so backfilling S/R zones doesn't mark FVG zones as replaced and vice versa
        zone_names: Optional[list[str]] = None
        if row_type == "zones":
            zone_names = [str(n) for n in set(r.get("name") for r in insert_rows if r.get("name"))]

        # For levels, scope replacement by level name so a split-source CSV
        # (e.g. RVW Daily-only vs Non-Daily-only) replaces only the names it
        # actually covers, leaving siblings under the same source intact.
        level_names: Optional[list[str]] = None
        if row_type == "levels":
            level_names = [str(n) for n in set(r.get("name") for r in insert_rows if r.get("name"))]

        backfill_history_id = backfill_ids.get(row_type, 0)

        replaced = await clear_date_range_for_backfill(
            repos,
            row_type,
            sources,
            tickers,
            min_ts,
            max_ts,
            backfill_history_id,
            zone_names,
            level_names,
        )
        total_replaced += replaced

    # In additive mode, yield every level row the live feed already covers. Without
    # this a thinned export (10m, or once-a-day) sits alongside the 5m live rows it
    # was meant to replace — and after force_replace it would sit in their place.
    total_skipped_covered = 0
    if not force_replace and parsed_rows_by_type.get("levels"):
        level_rows = cast(list[BackfillLevelRow], parsed_rows_by_type["levels"])
        kept, total_skipped_covered = await drop_rows_already_covered(repos, level_rows)
        parsed_rows_by_type["levels"] = cast(list[BackfillRow], kept)
        if total_skipped_covered:
            log_info(
                f"Backfill additive skip: {total_skipped_covered} of {len(level_rows)} level rows "
                f"already covered by live data; inserting {len(kept)} into gaps"
            )

    if not force_replace and parsed_rows_by_type.get("gaps"):
        csv_gaps = cast(list[BackfillGapRow], parsed_rows_by_type["gaps"])
        kept_gaps, skipped_gaps = await drop_gaps_already_covered(repos, csv_gaps)
        parsed_rows_by_type["gaps"] = cast(list[BackfillRow], kept_gaps)
        total_skipped_covered += skipped_gaps
        if skipped_gaps:
            log_info(
                f"Backfill additive skip: {skipped_gaps} of {len(csv_gaps)} gap rows "
                f"land on sessions the live feed already recorded"
            )

    # Insert rows by type
    total_inserted = 0
    total_skipped_duplicates = 0
    total_skipped_zero_price = 0

    for row_type, rows in parsed_rows_by_type.items():
        ins, dup, zero = await insert_rows_by_type(
            repos, row_type, rows, backfill_ids.get(row_type, 0)
        )
        total_inserted += ins
        total_skipped_duplicates += dup
        total_skipped_zero_price += zero

    # Post-step: replay price data against newly inserted zones to compute health
    if "zones" in parsed_rows_by_type:
        zone_tickers = {str(r["ticker"]) for r in parsed_rows_by_type["zones"] if r.get("ticker")}
        if zone_tickers:
            health_updated, health_killed = await _backfill_zone_health(repos, zone_tickers)
            log_info(f"Zone health post-step: {health_updated} degraded, {health_killed} killed")

    # Post-step: replay price data against newly inserted gaps to resolve filled_at
    if parsed_rows_by_type.get("gaps"):
        inserted_gaps = cast(list[BackfillGapRow], parsed_rows_by_type["gaps"])
        gaps_filled, gaps_open = await _backfill_gap_fills(
            repos,
            {r["ticker"] for r in inserted_gaps},
            min(r["created_at"] for r in inserted_gaps),
        )
        log_info(f"Gap fill post-step: {gaps_filled} resolved, {gaps_open} left open")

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
        replaced=total_replaced,
        inserted=total_inserted,
        skipped_already_covered=total_skipped_covered,
        skipped_duplicates=total_skipped_duplicates,
        skipped_zero_price=total_skipped_zero_price,
        errors=len(parse_errors),
        date_range=date_range,
    )
