"""
Alert Repository

Handles all database operations for trade alerts, level alerts, confidence records,
price levels, zones, and gaps.
"""

from __future__ import annotations

import json
from datetime import date, datetime, time
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal, Optional, cast
from uuid import UUID

if TYPE_CHECKING:
    import asyncpg

import pytz

from constants.alert_sources import NATIVE_ALERT_SOURCES
from constants.market import TIMEZONE_PT
from domain.types import (
    GapRow,
    LevelAlertRow,
    ParsedTradeAlertDict,
    QualificationExportRow,
    QualificationStatsDict,
    TradeAlertForBacktest,
    TradeAlertGroupedRow,
    TradeAlertWithQualification,
)
from utils.instruments import gap_fill_tolerance
from utils.logger import log_debug, log_info
from utils.time import now_pt, session_range_utc, trading_date_for

from .base import BaseRepository

# =============================================================================
# Backtest Qualification Batch Mode — state lives in utils/qual_batch.py.
# This module keeps flush (DB I/O) and re-exports for backward compat.
# =============================================================================
from utils.qual_batch import append_to_qual_batch, drain_qual_batch, is_qual_batch_enabled


async def flush_qual_batch(db_pool: asyncpg.Pool[asyncpg.Record]) -> int:
    """Flush all batched qualification entries to the database.

    Uses executemany with the same UPSERT query as the individual methods.

    Args:
        db_pool: Database connection pool

    Returns:
        Number of entries flushed
    """
    entries = drain_qual_batch()
    if not entries:
        return 0

    count = len(entries)

    try:
        async with db_pool.acquire() as conn:
            await conn.executemany(
                """
                INSERT INTO trade_alert_qualifications
                    (trade_alert_id, qualification_details, qualification_trace, trade_skip_reason, backtest_run_id)
                VALUES ($1, $2, $3, $4, $5)
                ON CONFLICT (trade_alert_id, COALESCE(backtest_run_id, '00000000-0000-0000-0000-000000000000'::uuid)) DO UPDATE SET
                    qualification_details = EXCLUDED.qualification_details,
                    qualification_trace = EXCLUDED.qualification_trace,
                    trade_skip_reason = EXCLUDED.trade_skip_reason,
                    created_at = now()
                """,
                entries,
            )
        return count
    except Exception as e:
        from utils.logger import log_error

        log_error(f"Failed to batch flush {count} qualification entries: {e}")
        return 0


class AlertRepository(BaseRepository):
    """Repository for alert data access."""

    async def get_trade_alerts(
        self,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        limit: int = 100,
        offset: int = 0,
        source_ticker_pairs: Optional[set[tuple[str, str]]] = None,
        hours_filter: str = "all",
        backtest_run_id: Optional[UUID] = None,
        native_mode: Optional[Literal["only", "exclude"]] = None,
    ) -> list[TradeAlertWithQualification]:
        """
        Get trade alerts with optional date filtering.
        Includes confidence/qualification data if available.

        Uses explicit backtest filtering controlled by the caller:
        - When backtest_run_id is provided: prefer quals from that run, fall back to live
        - When backtest_run_id is None: use only live quals (backtest_run_id IS NULL)

        Args:
            start_date: Optional start date filter (PT timezone)
            end_date: Optional end date filter (PT timezone)
            limit: Maximum number of results
            offset: Number of results to skip
            source_ticker_pairs: Optional set of (source, ticker) pairs to filter by
            hours_filter: Time filter - "rth" (0630-1300 PT weekdays), "extended" (outside RTH), or "all"
            backtest_run_id: When set, prefer qualifications from this backtest run

        Returns:
            List of trade alert dicts with confidence info
        """
        params: list[date | datetime | int | list[str] | UUID] = []
        param_idx = 1

        # Reserve $1 for backtest_run_id if provided
        if backtest_run_id is not None:
            params.append(backtest_run_id)
            param_idx = 2

        date_conditions, date_params, param_idx = self.build_date_range_conditions(
            "a.created_at", start_date, end_date, param_idx=param_idx
        )
        params.extend(date_params)

        # Add (source, ticker) pair filter if provided
        if source_ticker_pairs is not None:
            sources_list = [p[0] for p in source_ticker_pairs]
            tickers_list = [p[1] for p in source_ticker_pairs]
            date_conditions.append(
                f"EXISTS (SELECT 1 FROM unnest(${param_idx}::text[], ${param_idx + 1}::text[]) "
                f"AS p(source, ticker) WHERE p.source = a.source AND p.ticker = a.ticker)"
            )
            params.append(sources_list)
            params.append(tickers_list)
            param_idx += 2

        # Native-source scoping: "only" (Native Alerts feed) or "exclude" (TV feed).
        # Profile-independent — the native advisory sources are in no trading profile.
        if native_mode is not None:
            is_only = native_mode == "only"
            quantifier = "ANY" if is_only else "ALL"
            date_conditions.append(
                f"a.source {'=' if is_only else '<>'} {quantifier}(${param_idx}::text[])"
            )
            params.append(list(NATIVE_ALERT_SOURCES))
            param_idx += 1

        # Filter by trading hours
        if hours_filter == "rth":
            date_conditions.append(
                "EXTRACT(DOW FROM a.created_at AT TIME ZONE 'America/Los_Angeles') BETWEEN 1 AND 5"
                " AND (a.created_at AT TIME ZONE 'America/Los_Angeles')::time >= '06:30'"
                " AND (a.created_at AT TIME ZONE 'America/Los_Angeles')::time < '13:00'"
            )
        elif hours_filter == "extended":
            date_conditions.append(
                "(EXTRACT(DOW FROM a.created_at AT TIME ZONE 'America/Los_Angeles') NOT BETWEEN 1 AND 5"
                " OR (a.created_at AT TIME ZONE 'America/Los_Angeles')::time < '06:30'"
                " OR (a.created_at AT TIME ZONE 'America/Los_Angeles')::time >= '13:00')"
            )

        if backtest_run_id is None:
            # Actual mode: show only alerts received live (created_by_backfill_id
            # IS NULL), INCLUDING live rows later soft-replaced by a backfill prime
            # — those were still received live, so they belong in the Actual view.
            # Mirrors get_trade_alerts_for_backtest(alert_origin="live"). Backfill-
            # primed rows (e.g. EMATAG backtest priming) are excluded; they belong
            # to the Backtest view.
            date_conditions.append("a.created_by_backfill_id IS NULL")
        else:
            # Backtest mode: active rows only (latest backfill batch + any live
            # row not yet soft-replaced).
            date_conditions.append("a.replaced_by_backfill_id IS NULL")
        where_clause = f"WHERE {' AND '.join(date_conditions)}" if date_conditions else ""

        # Build effective_quals CTE based on mode
        if backtest_run_id is not None:
            # Backtest mode: prefer quals from specified run, fall back to live
            effective_quals_cte = """
            effective_quals AS (
                SELECT DISTINCT ON (c.trade_alert_id)
                    c.id,
                    c.trade_alert_id,
                    c.qualification_details,
                    c.qualification_trace,
                    c.trade_skip_reason,
                    c.backtest_run_id
                FROM trade_alert_qualifications c
                WHERE c.backtest_run_id = $1 OR c.backtest_run_id IS NULL
                ORDER BY
                    c.trade_alert_id,
                    CASE WHEN c.backtest_run_id = $1 THEN 0 ELSE 1 END,
                    c.created_at DESC
            )"""
            # Traded check: backtest trades from this run, or live trades
            traded_filter = """
                    WHERE t.trade_alert_qualification_id = eq.id
                      AND (
                          eq.backtest_run_id = $1
                          OR eq.backtest_run_id IS NULL
                      )"""
        else:
            # Actual mode: live quals only
            effective_quals_cte = """
            effective_quals AS (
                SELECT DISTINCT ON (c.trade_alert_id)
                    c.id,
                    c.trade_alert_id,
                    c.qualification_details,
                    c.qualification_trace,
                    c.trade_skip_reason,
                    c.backtest_run_id
                FROM trade_alert_qualifications c
                WHERE c.backtest_run_id IS NULL
                ORDER BY c.trade_alert_id, c.created_at DESC
            )"""
            traded_filter = """
                    WHERE t.trade_alert_qualification_id = eq.id
                      AND t.backtest_run_id IS NULL"""

        query = f"""
            WITH {effective_quals_cte}
            SELECT
                a.id,
                a.created_at as timestamp,
                a.ticker,
                a.source,
                a.bias,
                a.price,
                a.tv_alert_message,
                a.icons,
                a.alert_tvid,
                eq.id as trade_alert_qualification_id,
                eq.qualification_details,
                eq.qualification_trace,
                eq.trade_skip_reason,
                eq.backtest_run_id,
                EXISTS (
                    SELECT 1 FROM keryx_trades t
                    {traded_filter}
                      AND t.status IN ('open', 'closed', 'closing')
                ) as traded,
                EXISTS (
                    SELECT 1 FROM keryx_trades t
                    {traded_filter}
                      AND t.status = 'pending_approval'
                ) as pending_approval,
                EXISTS (
                    SELECT 1 FROM keryx_trades t
                    {traded_filter}
                      AND t.status = 'pending'
                ) as pending_entry,
                EXISTS (
                    SELECT 1 FROM keryx_trades t
                    {traded_filter}
                      AND t.status = 'cancelled'
                ) as cancelled,
                -- For FVGREV alerts: resolve zone DB id from zone TVID
                CASE WHEN a.source = 'FVGREV' AND a.zone_tvid IS NOT NULL THEN (
                    SELECT z.id FROM zones z
                    WHERE z.tvid = a.zone_tvid
                    LIMIT 1
                ) END as zone_id
            FROM trade_alerts a
            LEFT JOIN effective_quals eq ON eq.trade_alert_id = a.id
            {where_clause}
            ORDER BY a.created_at DESC
            LIMIT ${param_idx} OFFSET ${param_idx + 1}
        """

        params.extend([limit, offset])
        return cast(list[TradeAlertWithQualification], await self.fetch(query, *params))

    async def get_trade_alerts_for_backtest(
        self,
        session_start_utc: datetime,
        session_end_utc: datetime,
        ticker: Optional[str] = None,
        alert_origin: Literal["backfill", "live"] = "backfill",
    ) -> list[TradeAlertForBacktest]:
        """
        Get trade alerts for backtesting within a session range.

        Args:
            session_start_utc: Session start (prev day 15:00 PT as UTC)
            session_end_utc: Session end (trading date 15:00 PT as UTC)
            ticker: If set, only load alerts for this ticker
            alert_origin: Which alert source to replay (default "backfill"):
              - "backfill": only rows inserted by a CSV backfill run AND not
                themselves replaced by a later backfill. Empty for date ranges
                that have never been backfilled (or backfilled before
                migration 155). This is the BT default.
              - "live": only rows received via the live webhook. Includes
                soft-replaced live rows (preserved across backfill), so the
                BT can replay what production actually saw — regardless of
                whether a later backfill has since marked those rows as
                replaced.

        Returns:
            List of trade alert dicts with stored confidence if available
        """
        if alert_origin == "backfill":
            origin_conditions = [
                "a.created_by_backfill_id IS NOT NULL",
                "a.replaced_by_backfill_id IS NULL",
            ]
        elif alert_origin == "live":
            origin_conditions = ["a.created_by_backfill_id IS NULL"]
        else:
            raise ValueError(f"Invalid alert_origin: {alert_origin!r}")

        conditions = [
            "a.created_at >= $1 AND a.created_at < $2",
            "a.bias IS NOT NULL",
            *origin_conditions,
        ]
        params: list[object] = [session_start_utc, session_end_utc]
        if ticker:
            params.append(ticker)
            conditions.append(f"a.ticker = ${len(params)}")

        query = f"""
            SELECT a.id, a.ticker, a.bias, a.price,
                   a.source, a.tv_alert_message, a.created_at as timestamp,
                   a.metadata
            FROM trade_alerts a
            WHERE {" AND ".join(conditions)}
            ORDER BY a.created_at
        """

        return cast(list[TradeAlertForBacktest], await self.fetch(query, *params))

    async def get_level_alerts(
        self,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[LevelAlertRow]:
        """
        Get level alerts (informational proximity alerts).

        Args:
            start_date: Optional start date filter (PT timezone)
            end_date: Optional end date filter (PT timezone)
            limit: Maximum number of results
            offset: Number of results to skip

        Returns:
            List of level alert dicts
        """
        date_conditions, date_params, param_idx = self.build_date_range_conditions(
            "a.created_at", start_date, end_date, param_idx=1
        )
        params: list[datetime | int] = list(date_params)
        where_clause = f"WHERE {' AND '.join(date_conditions)}" if date_conditions else ""

        query = f"""
            SELECT
                a.id,
                a.created_at as timestamp,
                a.ticker,
                a.source,
                a.level_name,
                a.level_price,
                a.current_price,
                a.distance,
                a.proximity_type,
                a.tv_alert_message,
                a.icons
            FROM level_alerts a
            {where_clause}
            ORDER BY a.created_at DESC
            LIMIT ${param_idx} OFFSET ${param_idx + 1}
        """

        params.extend([limit, offset])
        return cast(list[LevelAlertRow], await self.fetch(query, *params))

    async def get_alert_by_id(  # type: ignore[explicit-any]  # Complex join result
        self, alert_id: UUID
    ) -> Optional[dict[str, Any]]:
        """
        Get a single trade alert by ID with confidence data.

        Args:
            alert_id: The alert ID

        Returns:
            Alert dict or None if not found
        """
        query = """
            SELECT
                a.id,
                a.created_at as timestamp,
                a.ticker,
                a.source,
                a.bias,
                a.price,
                a.tv_alert_message,
                a.icons,
                a.metadata,
                c.id as trade_alert_qualification_id,
                EXISTS (
                    SELECT 1 FROM keryx_trades t
                    JOIN trade_alert_qualifications c2 ON t.trade_alert_qualification_id = c2.id
                    WHERE c2.trade_alert_id = a.id AND t.status IN ('open', 'closed', 'closing')
                ) as traded
            FROM trade_alerts a
            LEFT JOIN trade_alert_qualifications c ON c.trade_alert_id = a.id AND c.backtest_run_id IS NULL
            WHERE a.id = $1
        """
        return await self.fetchrow(query, alert_id)

    # =========================================================================
    # Storage Methods (moved from TradeManager)
    # =========================================================================

    async def store_trade_alert(
        self, alert: ParsedTradeAlertDict, timezone: str = TIMEZONE_PT
    ) -> tuple[UUID, bool]:
        """
        Store trade alert with deduplication.

        This method only stores the alert metadata (no qualification data).

        Args:
            alert: dict with ticker, source, direction, price, message, icons, timestamp
            timezone: Timezone for timestamp parsing

        Returns:
            Tuple of (alert_id, is_new) where is_new indicates if this was a new insert
        """
        tz = pytz.timezone(timezone)
        ticker = alert.get("ticker")
        source = alert.get("source", "FVGREV")
        message = alert.get("message", "")
        price = Decimal(str(alert["price"])) if alert.get("price") else None
        direction = alert.get("direction")

        # Parse custom timestamp if provided (datetime object or ISO format string)
        custom_timestamp = None
        ts = alert.get("timestamp")
        if ts is not None:
            from datetime import datetime as dt

            try:
                if isinstance(ts, dt):
                    # Already a datetime object
                    custom_timestamp = ts
                elif isinstance(ts, str):
                    # Parse ISO format string
                    if ts.endswith("Z"):
                        ts = ts[:-1] + "+00:00"
                    custom_timestamp = dt.fromisoformat(ts)

                # Localize if naive
                if custom_timestamp and custom_timestamp.tzinfo is None:
                    custom_timestamp = tz.localize(custom_timestamp)
            except (ValueError, AttributeError) as e:
                log_debug(f"Failed to parse custom timestamp: {e}")

        # Dedup window collapses genuine re-deliveries of the same alert. NWC
        # fires several distinct formations on one bar at the same close
        # price/direction (the chart-TF funnel pick + the MTF U paths), so a
        # price+bias key would collapse them into a single row and silently drop
        # every loser's TTS. For NWC the key is instead the per-fire tvid —
        # re-deliveries share it; distinct formations don't — so each co-fired
        # formation stores and announces. Other sources keep the price+bias key.
        nwc_tvid = (alert.get("metadata") or {}).get("tvid") if source == "NWC" else None
        if nwc_tvid:
            existing = await self.fetchrow(
                """
                SELECT id
                FROM trade_alerts
                WHERE ticker = $1
                AND source = $2
                AND metadata->>'tvid' = $3
                AND created_at > NOW() - INTERVAL '60 seconds'
                ORDER BY created_at DESC
                LIMIT 1
            """,
                ticker,
                source,
                nwc_tvid,
            )
        else:
            existing = await self.fetchrow(
                """
                SELECT id
                FROM trade_alerts
                WHERE ticker = $1
                AND source = $2
                AND price = $3
                AND bias = $4
                AND created_at > NOW() - INTERVAL '60 seconds'
                ORDER BY created_at DESC
                LIMIT 1
            """,
                ticker,
                source,
                price,
                direction,
            )

        if existing:
            log_debug(f"Duplicate trade alert detected, using existing ID: {existing['id']}")
            return existing["id"], False

        # Get metadata (FVGREV alerts include confirm_time, tvid, etc.)
        # asyncpg requires JSON string for JSONB inserts (auto-deserialization only applies to reads)
        raw_metadata = alert.get("metadata")
        metadata = json.dumps(raw_metadata) if raw_metadata else None
        alert_tvid = alert.get("alert_tvid")
        zone_tvid = alert.get("zone_tvid")

        if custom_timestamp:
            row = await self.fetchrow(
                """
                INSERT INTO trade_alerts (created_at, ticker, source, bias, price, tv_alert_message, icons, metadata, alert_tvid, zone_tvid)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
                ON CONFLICT (ticker, source, bias, created_at)
                    WHERE replaced_by_backfill_id IS NULL
                DO UPDATE SET price = EXCLUDED.price,
                             tv_alert_message = EXCLUDED.tv_alert_message,
                             metadata = EXCLUDED.metadata,
                             alert_tvid = EXCLUDED.alert_tvid,
                             zone_tvid = EXCLUDED.zone_tvid
                RETURNING id
            """,
                custom_timestamp,
                ticker,
                source,
                direction,
                price,
                message,
                alert.get("icons"),
                metadata,
                alert_tvid,
                zone_tvid,
            )
        else:
            row = await self.fetchrow(
                """
                INSERT INTO trade_alerts (ticker, source, bias, price, tv_alert_message, icons, metadata, alert_tvid, zone_tvid)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                RETURNING id
            """,
                ticker,
                source,
                direction,
                price,
                message,
                alert.get("icons"),
                metadata,
                alert_tvid,
                zone_tvid,
            )
        assert row is not None  # INSERT RETURNING always returns a row
        return UUID(str(row["id"])), True

    async def insert_backfill_trade_alert(
        self,
        created_at: datetime,
        ticker: str,
        source: str,
        direction: str,
        price: Decimal,
        tv_alert_message: str,
        backfill_history_id: int,
        icons: str | None = None,
        metadata: str | None = None,
        alert_tvid: str | None = None,
        zone_tvid: str | None = None,
    ) -> UUID | None:
        """Insert a trade alert from CSV backfill. Returns None if the row already exists.

        backfill_history_id is the FK to the backfill_history row that produced
        this insert — written to `created_by_backfill_id` so BT runs can later
        filter to backfill-only alerts (the default) vs live-only alerts.

        Additive backfill does not clear the range first, so a collision against
        idx_trade_alerts_backfill_unique means the alert is already on file.
        """
        row = await self.fetchrow(
            """
            INSERT INTO trade_alerts (created_at, ticker, source, bias, price, tv_alert_message, icons, metadata, alert_tvid, zone_tvid, created_by_backfill_id)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
            ON CONFLICT DO NOTHING
            RETURNING id
            """,
            created_at,
            ticker,
            source,
            direction,
            price,
            tv_alert_message,
            icons,
            metadata,
            alert_tvid,
            zone_tvid,
            backfill_history_id,
        )
        return UUID(str(row["id"])) if row else None

    # ── Level alert backfill methods ────────────────────────────────

    async def insert_backfill_level_alert(
        self,
        created_at: datetime,
        ticker: str,
        source: str,
        level_name: str,
        level_price: Decimal,
        current_price: Decimal,
        distance: Decimal,
        proximity_type: str,
        tv_alert_message: str,
    ) -> bool:
        """Insert a level alert from CSV backfill, skipping duplicates. Returns True if inserted."""
        result = await self.execute(
            """
            INSERT INTO level_alerts (created_at, ticker, source, level_name, level_price,
                                      current_price, distance, proximity_type, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
            ON CONFLICT DO NOTHING
            """,
            created_at,
            ticker,
            source,
            level_name,
            level_price,
            current_price,
            distance,
            proximity_type,
            tv_alert_message,
        )
        return "INSERT 0 1" in result

    async def delete_level_alerts_by_source_ticker_daterange(
        self,
        sources: list[str],
        tickers: list[str],
        start: datetime,
        end: datetime,
    ) -> int:
        """Delete level alerts matching sources, tickers, and date range. Returns count deleted."""
        if not sources or not tickers:
            return 0
        result = await self.execute(
            """
            DELETE FROM level_alerts
            WHERE source = ANY($1)
            AND ticker = ANY($2)
            AND created_at >= $3
            AND created_at <= $4
            """,
            sources,
            tickers,
            start,
            end,
        )
        if result and result.startswith("DELETE"):
            try:
                return int(result.split()[1])
            except (IndexError, ValueError):
                return 0
        return 0

    async def store_level_alert(
        self,
        ticker: str,
        source: str,
        level_name: str,
        level_price: float,
        current_price: float,
        distance: float,
        proximity_type: str,
        tv_alert_message: str,
        icons: Optional[str] = None,
    ) -> UUID:
        """
        Store level proximity alert.

        Args:
            ticker: Ticker symbol (SPX, MES, etc.)
            source: Source indicator (levels.pine, price.pine, etc.)
            level_name: Level name (vwap, poc, settlement, etc.)
            level_price: Price of the level
            current_price: Current market price
            distance: Distance from level in points
            proximity_type: Type of proximity (near, cross, above, below)
            tv_alert_message: Original TradingView alert message
            icons: Display icons

        Returns:
            UUID of level_alert record
        """
        row = await self.fetchrow(
            """
            INSERT INTO level_alerts (
                ticker, source, level_name, level_price, current_price,
                distance, proximity_type, tv_alert_message, icons
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
            RETURNING id
        """,
            ticker,
            source,
            level_name,
            Decimal(str(level_price)),
            Decimal(str(current_price)),
            Decimal(str(distance)),
            proximity_type,
            tv_alert_message,
            icons,
        )
        assert row is not None  # INSERT RETURNING always returns a row
        return UUID(str(row["id"]))

    async def store_qualification(
        self,
        alert_id: UUID,
        qualification_result,
        backtest_run_id: Optional[UUID] = None,
    ) -> UUID:
        """
        Store or update qualification record.

        Uses UPSERT to update existing qualification if one exists for the alert+run combo.
        This prevents duplicate records during reprocessing.

        In batch mode (backtests), accumulates entries and returns a placeholder UUID.
        Flush with flush_qual_batch() at end of day.

        Args:
            alert_id: Alert UUID
            qualification_result: TradeAlertQualificationResult object
            backtest_run_id: Optional backtest run ID (None for live trading)

        Returns:
            UUID of qualification record (created or updated), or alert_id as placeholder in batch mode
        """
        return await self.upsert_qualification(
            alert_id,
            action=qualification_result.action,
            tags=qualification_result.tags,
            skip_reason=qualification_result.skip_reason,
            nearest_support=qualification_result.nearest_support,
            nearest_resistance=qualification_result.nearest_resistance,
            qualification_trace=qualification_result.qualification_trace,
            backtest_run_id=backtest_run_id,
        )

    async def upsert_qualification(
        self,
        alert_id: UUID,
        *,
        action: str,
        tags: list[str],
        skip_reason: Optional[str] = None,
        nearest_support: Optional[object] = None,
        nearest_resistance: Optional[object] = None,
        qualification_trace: Optional[object] = None,
        backtest_run_id: Optional[UUID] = None,
    ) -> UUID:
        """Plain-args UPSERT of a qualification row (the SQL primitive behind
        `store_qualification`). Lets callers outside services.trading record a
        qualification without constructing a TradeAlertQualificationResult.

        Batch mode accumulates non-"trade" records (flushed via
        flush_qual_batch); action="trade" always writes immediately because
        trades reference the row via FK.
        """
        import json

        details: dict[str, object] = {
            "action": action,
            "skip_reason": skip_reason,
            "tags": tags,
            "nearest_support": nearest_support,
            "nearest_resistance": nearest_resistance,
        }
        details_json = json.dumps(details)
        trace_json = json.dumps(qualification_trace) if qualification_trace else None

        if is_qual_batch_enabled() and action != "trade":
            append_to_qual_batch((alert_id, details_json, trace_json, skip_reason, backtest_run_id))
            return alert_id  # Placeholder — real ID assigned during flush

        row = await self.fetchrow(
            """
            INSERT INTO trade_alert_qualifications (trade_alert_id, qualification_details, qualification_trace, trade_skip_reason, backtest_run_id)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (trade_alert_id, COALESCE(backtest_run_id, '00000000-0000-0000-0000-000000000000'::uuid)) DO UPDATE SET
                qualification_details = EXCLUDED.qualification_details,
                qualification_trace = EXCLUDED.qualification_trace,
                trade_skip_reason = EXCLUDED.trade_skip_reason,
                created_at = now()
            RETURNING id
        """,
            alert_id,
            details_json,
            trace_json,
            skip_reason,
            backtest_run_id,
        )
        assert row is not None  # INSERT/UPSERT RETURNING always returns a row
        return UUID(str(row["id"]))

    # Keep old method name as alias for backward compatibility during transition

    async def store_early_disqualification(
        self,
        alert_id: UUID,
        skip_reason: str,
        backtest_run_id: Optional[UUID] = None,
    ) -> UUID:
        """
        Store a disqualification record for alerts rejected before full qualification.

        Used when an alert's (source, ticker) doesn't match the profile's configured
        alert types. Creates a qualification record with the skip reason,
        so the UI can show why the alert was ignored.

        In batch mode (backtests), accumulates entries and returns a placeholder UUID.

        Args:
            alert_id: Alert UUID
            skip_reason: Why this alert was rejected (e.g., "alert_source_ticker_not_configured")
            backtest_run_id: Optional backtest run ID (None for live trading)

        Returns:
            UUID of qualification record (created or updated), or alert_id as placeholder in batch mode
        """
        import json

        details: dict[str, object] = {
            "action": "skip",
            "skip_reason": skip_reason,
            "tags": [],
            "nearest_support": None,
            "nearest_resistance": None,
        }

        details_json = json.dumps(details)

        if is_qual_batch_enabled():
            append_to_qual_batch((alert_id, details_json, None, skip_reason, backtest_run_id))
            return alert_id  # Placeholder

        row = await self.fetchrow(
            """
            INSERT INTO trade_alert_qualifications (trade_alert_id, qualification_details, trade_skip_reason, backtest_run_id)
            VALUES ($1, $2, $3, $4)
            ON CONFLICT (trade_alert_id, COALESCE(backtest_run_id, '00000000-0000-0000-0000-000000000000'::uuid)) DO UPDATE SET
                qualification_details = EXCLUDED.qualification_details,
                trade_skip_reason = EXCLUDED.trade_skip_reason,
                created_at = now()
            RETURNING id
            """,
            alert_id,
            details_json,
            skip_reason,
            backtest_run_id,
        )
        assert row is not None  # INSERT/UPSERT RETURNING always returns a row
        return UUID(str(row["id"]))

    async def has_recent_directional_alert(
        self,
        *,
        source: str,
        ticker: str,
        bias: str,
        window_start: datetime,
        window_end: datetime,
    ) -> bool:
        """True if a same-source same-direction alert fired in
        [window_start, window_end). Used by the HTFMR FVG-overlap gate."""
        row = await self.fetchrow(
            """
            SELECT 1
            FROM trade_alerts
            WHERE source = $1
              AND ticker = $2
              AND bias = $3
              AND created_at >= $4
              AND created_at < $5
            LIMIT 1
            """,
            source,
            ticker,
            bias,
            window_start,
            window_end,
        )
        return row is not None

    async def get_qualification_stats_for_run(
        self, run_id: UUID, day_start, day_end
    ) -> QualificationStatsDict:
        """
        Get alert qualification statistics for a backtest run.

        Args:
            run_id: Backtest run UUID
            day_start: Start of day datetime
            day_end: End of day datetime

        Returns:
            Dict with alerts_total, alerts_traded, alerts_skipped
        """
        row = await self.fetchrow(
            """
            SELECT
                COUNT(*) as total,
                COUNT(CASE WHEN t.id IS NOT NULL THEN 1 END) as traded,
                COUNT(CASE WHEN q.trade_skip_reason IS NOT NULL THEN 1 END) as skipped
            FROM trade_alert_qualifications q
            JOIN trade_alerts ta ON q.trade_alert_id = ta.id
            LEFT JOIN keryx_trades t ON t.trade_alert_qualification_id = q.id
            WHERE q.backtest_run_id = $1
            AND ta.created_at >= $2
            AND ta.created_at < $3
            """,
            run_id,
            day_start,
            day_end,
        )
        return QualificationStatsDict(
            alerts_total=row["total"] if row else 0,
            alerts_traded=row["traded"] if row else 0,
            alerts_skipped=row["skipped"] if row else 0,
        )

    async def get_qualifications_for_run(
        self, backtest_run_id: UUID
    ) -> list[QualificationExportRow]:
        """Get all qualifications with alert details for a backtest run.

        Used for Excel export — returns source, ticker, timestamp, action,
        skip_reason, and qualification_details for each qualification.

        Args:
            backtest_run_id: Backtest run UUID

        Returns:
            List of dicts with qualification + alert fields
        """
        rows = await self.fetch(
            """
            SELECT
                q.id,
                ta.source,
                ta.ticker,
                ta.bias,
                ta.price,
                ta.created_at as alert_timestamp,
                q.qualification_details,
                q.trade_skip_reason,
                q.created_at as qual_created_at
            FROM trade_alert_qualifications q
            JOIN trade_alerts ta ON q.trade_alert_id = ta.id
            WHERE q.backtest_run_id = $1
            ORDER BY ta.created_at
            """,
            backtest_run_id,
        )
        return [cast(QualificationExportRow, dict(r)) for r in rows]

    async def get_qualification_stats_for_day(self, day_start, day_end) -> QualificationStatsDict:
        """
        Get alert qualification statistics for live/sim trading (no backtest).

        Args:
            day_start: Start of day datetime
            day_end: End of day datetime

        Returns:
            Dict with alerts_total, alerts_traded, alerts_skipped
        """
        row = await self.fetchrow(
            """
            SELECT
                COUNT(*) as total,
                COUNT(CASE WHEN t.id IS NOT NULL THEN 1 END) as traded,
                COUNT(CASE WHEN q.trade_skip_reason IS NOT NULL THEN 1 END) as skipped
            FROM trade_alert_qualifications q
            JOIN trade_alerts ta ON q.trade_alert_id = ta.id
            LEFT JOIN keryx_trades t ON t.trade_alert_qualification_id = q.id
            WHERE q.backtest_run_id IS NULL
            AND ta.created_at >= $1
            AND ta.created_at < $2
            """,
            day_start,
            day_end,
        )
        return QualificationStatsDict(
            alerts_total=row["total"] if row else 0,
            alerts_traded=row["traded"] if row else 0,
            alerts_skipped=row["skipped"] if row else 0,
        )

    async def store_level(
        self,
        ticker: str,
        name: str,
        price: float,
        source: Optional[str] = None,
        display_name: Optional[str] = None,
        tv_alert_message: Optional[str] = None,
    ) -> None:
        """
        Store a level snapshot.

        Always inserts a new row so that created_at reflects when data
        was last received (used by staleness checks for dynamic sources).

        Args:
            ticker: Ticker symbol
            name: Level name (vwap, poc, etc.)
            price: Level price
            source: Source indicator
            display_name: Display name for UI
            tv_alert_message: Original TradingView alert message
        """
        await self.execute(
            """
            INSERT INTO levels (ticker, name, price, source, display_name, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
        """,
            ticker,
            name,
            Decimal(str(price)),
            source,
            display_name,
            tv_alert_message,
        )

    async def store_zone(
        self,
        ticker: str,
        zone_type: str,
        top: float,
        bottom: float,
        source: Optional[str] = None,
        tv_alert_message: Optional[str] = None,
        tvid: Optional[str] = None,
    ) -> Optional[int]:
        """
        Store a new FVG zone if it doesn't already exist.

        Args:
            ticker: Ticker symbol
            zone_type: Zone type (bull_fvg, bear_fvg, etc.)
            top: Top price of zone
            bottom: Bottom price of zone
            source: Source indicator
            tv_alert_message: Original TradingView alert message
            tvid: 6-digit TradingView zone ID
        """
        if "bull" in zone_type:
            zone_name = "demand"
        elif "bear" in zone_type:
            zone_name = "supply"
        else:
            zone_name = zone_type

        # TV may re-send the same zone with shifted boundaries
        if tvid:
            existing_tvid = await self.fetchrow(
                """
                SELECT id FROM zones
                WHERE ticker = $1 AND tvid = $2
                  AND invalidated_at IS NULL
                  AND replaced_by_backfill_id IS NULL
            """,
                ticker,
                tvid,
            )
            if existing_tvid:
                await self.execute(
                    """
                    UPDATE zones SET top_price = $2, bottom_price = $3, tv_alert_message = $4
                    WHERE id = $1
                """,
                    existing_tvid["id"],
                    Decimal(str(top)),
                    Decimal(str(bottom)),
                    tv_alert_message,
                )
                return int(existing_tvid["id"])

        # Zones without tvid fall back to price proximity
        existing = await self.fetchrow(
            """
            SELECT id FROM zones
            WHERE ticker = $1 AND name = $2
              AND ABS(top_price - $3) < 0.25
              AND ABS(bottom_price - $4) < 0.25
              AND invalidated_at IS NULL
              AND replaced_by_backfill_id IS NULL
        """,
            ticker,
            zone_name,
            top,
            bottom,
        )

        if existing:
            return None

        zone_id: int = await self.fetchval(
            """
            INSERT INTO zones (ticker, name, top_price, bottom_price, tv_alert_message, tvid)
            VALUES ($1, $2, $3, $4, $5, $6)
            RETURNING id
        """,
            ticker,
            zone_name,
            Decimal(str(top)),
            Decimal(str(bottom)),
            tv_alert_message,
            tvid,
        )
        return zone_id

    async def store_gap(
        self,
        ticker: str,
        distance: float,
        direction: str,
        fill_price: float,
        tv_alert_message: Optional[str] = None,
    ) -> bool:
        """
        Store today's gap.

        Returns True when a row was written, False when this session's gap was already
        stored. Callers gate their broadcast/TTS on that — otherwise a redelivery
        announces the same gap again.

        A gap is once-per-session state: key-daily-levels.pine emits it at the first
        confirmed RTH bar and it describes the whole day. TradingView redelivers that
        same alert — MES received five identical ON payloads on 2026-07-08 — hence the
        session guard.

        This does NOT retire the previous session's gap. `filled_at` means one thing
        only: price reached `fill_price`. An unfilled gap stays unfilled — and stays
        active — until price actually gets there, however many sessions that takes.
        The UPDATE that used to live here stamped filled_at=NOW() on whatever was still
        open, which recorded a fill that never happened (2026-07-09 MNQ: session low
        29615.50 against a 29500 target, stamped filled the moment the next payload
        arrived).

        Args:
            ticker: Ticker symbol
            distance: Gap distance in points
            direction: Gap direction (up, down)
            fill_price: Price where gap would be filled
            tv_alert_message: Original TradingView alert message
        """
        session_start, session_end = session_range_utc(trading_date_for(now_pt()))
        already_stored = await self.fetchrow(
            """
            SELECT 1 FROM gaps
            WHERE ticker = $1 AND created_at >= $2 AND created_at < $3
              AND replaced_by_backfill_id IS NULL
            LIMIT 1
        """,
            ticker,
            session_start,
            session_end,
        )
        if already_stored:
            log_debug(f"Gap already stored this session for {ticker}; ignoring redelivery")
            return False

        await self.execute(
            """
            INSERT INTO gaps (ticker, distance, direction, fill_price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5)
        """,
            ticker,
            Decimal(str(distance)),
            direction,
            Decimal(str(fill_price)),
            tv_alert_message,
        )

        log_info(
            f"Gap detected: {ticker} gap {direction} {distance:.2f} pts, fill @ {fill_price:.2f}"
        )
        return True

    async def mark_filled_gaps(self, ticker: str, price: float) -> list[GapRow]:
        """
        Mark gaps as filled when price comes within `gap_fill_tolerance` of fill level.

        Fills within a band, not on an exact touch — price that trades to within a tick
        of the level and turns has filled the gap. 5 MNQ pts, 2 on MES.

        Not scoped to the current session: an unfilled gap stays active until price
        reaches it, so this legitimately fills a gap left open days ago. That is the
        point, not a leak — nothing else ever closes one.

        Args:
            ticker: Ticker symbol
            price: Current price

        Returns:
            List of filled gap records
        """
        filled_gaps = await self.fetch(
            """
            UPDATE gaps
            SET filled_at = NOW()
            WHERE ticker = $1
              AND filled_at IS NULL
              AND replaced_by_backfill_id IS NULL
              AND (
                (direction = 'up' AND $2 <= fill_price + $3) OR
                (direction = 'down' AND $2 >= fill_price - $3)
              )
            RETURNING *
        """,
            ticker,
            Decimal(str(price)),
            Decimal(str(gap_fill_tolerance(ticker))),
        )

        for gap in filled_gaps:
            log_info(
                f"Gap filled: {ticker} {gap['direction']} gap of {gap['distance']:.2f} pts filled @ {price:.2f}"
            )

        return cast(list[GapRow], [dict(g) for g in filled_gaps])

    async def get_gaps_from(self, ticker: str, start: datetime) -> list[GapRow]:
        """Live (unreplaced) gaps for a ticker from `start` onwards, oldest first."""
        rows = await self.fetch(
            """
            SELECT * FROM gaps
            WHERE ticker = $1 AND created_at >= $2 AND replaced_by_backfill_id IS NULL
            ORDER BY created_at
        """,
            ticker,
            start,
        )
        return cast(list[GapRow], [dict(r) for r in rows])

    async def mark_gaps_filled(self, updates: list[tuple[datetime, UUID]]) -> int:
        """Stamp each gap with the moment it actually filled. Backfill post-step only —
        live fills go through mark_filled_gaps, which stamps NOW()."""
        if not updates:
            return 0
        await self.execute(
            """
            UPDATE gaps SET filled_at = u.filled_at
            FROM unnest($1::timestamptz[], $2::uuid[]) AS u(filled_at, gap_id)
            WHERE gaps.id = u.gap_id
        """,
            [filled_at for filled_at, _ in updates],
            [gap_id for _, gap_id in updates],
        )
        return len(updates)

    async def insert_backfill_gap(
        self,
        created_at: datetime,
        ticker: str,
        distance: Decimal,
        direction: str,
        fill_price: Decimal,
        tv_alert_message: str,
    ) -> bool:
        """Insert a gap record from CSV backfill. Soft-replace clears the range first."""
        result = await self.execute(
            """
            INSERT INTO gaps (ticker, distance, direction, fill_price, created_at, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
            ON CONFLICT DO NOTHING
        """,
            ticker,
            distance,
            direction,
            fill_price,
            created_at,
            tv_alert_message,
        )
        return "INSERT 0 1" in result

    async def soft_replace_gaps_for_backfill(
        self,
        tickers: list[str],
        min_ts: datetime,
        max_ts: datetime,
        backfill_history_id: int,
    ) -> int:
        """Soft-replace gaps in the given ticker/date range before backfill."""
        result = await self.execute(
            """
            UPDATE gaps SET replaced_by_backfill_id = $4
            WHERE ticker = ANY($1)
            AND created_at >= $2
            AND created_at <= $3
            AND replaced_by_backfill_id IS NULL
        """,
            tickers,
            min_ts,
            max_ts,
            backfill_history_id,
        )
        return self.parse_row_count(result)

    async def get_qualification_with_alert(  # type: ignore[explicit-any]  # Complex join
        self, alert_id: UUID, backtest_run_id: Optional[UUID] = None
    ) -> Optional[dict[str, Any]]:
        """
        Get qualification record with associated alert data.

        Args:
            alert_id: UUID of the trade alert
            backtest_run_id: Optional backtest run ID (None for live trading)

        Returns:
            Dict with qualification and alert fields, or None if not found
        """
        if backtest_run_id:
            row = await self.fetchrow(
                """
                SELECT
                    c.*,
                    a.ticker,
                    a.bias,
                    a.tv_alert_message,
                    a.price,
                    a.created_at
                FROM trade_alert_qualifications c
                JOIN trade_alerts a ON c.trade_alert_id = a.id
                WHERE a.id = $1 AND c.backtest_run_id = $2
                """,
                alert_id,
                backtest_run_id,
            )
        else:
            row = await self.fetchrow(
                """
                SELECT
                    c.*,
                    a.ticker,
                    a.bias,
                    a.tv_alert_message,
                    a.price,
                    a.created_at
                FROM trade_alert_qualifications c
                JOIN trade_alerts a ON c.trade_alert_id = a.id
                WHERE a.id = $1 AND c.backtest_run_id IS NULL
                """,
                alert_id,
            )
        return dict(row) if row else None

    # Keep old method name as alias for backward compatibility
    async def get_confidence_with_alert(  # type: ignore[explicit-any]  # Alias
        self, alert_id: UUID
    ) -> Optional[dict[str, Any]]:
        """Alias for get_qualification_with_alert for backward compatibility."""
        return await self.get_qualification_with_alert(alert_id)

    async def update_qualification_trace(
        self, alert_id: UUID, trace: str, backtest_run_id: Optional[UUID] = None
    ) -> None:
        """
        Update the qualification trace for an alert's qualification record.

        Args:
            alert_id: UUID of the trade alert
            trace: JSON string of the qualification trace
            backtest_run_id: Optional backtest run ID (None for live trading)
        """
        if backtest_run_id:
            await self.execute(
                """
                UPDATE trade_alert_qualifications
                SET qualification_trace = $1
                WHERE trade_alert_id = $2 AND backtest_run_id = $3
                """,
                trace,
                alert_id,
                backtest_run_id,
            )
        else:
            await self.execute(
                """
                UPDATE trade_alert_qualifications
                SET qualification_trace = $1
                WHERE trade_alert_id = $2 AND backtest_run_id IS NULL
                """,
                trace,
                alert_id,
            )

    async def set_trade_skip_reason(
        self, alert_id: UUID, skip_reason: str, backtest_run_id: Optional[UUID] = None
    ) -> None:
        """
        Set the trade_skip_reason for a qualified alert that was blocked from trading.

        Args:
            alert_id: UUID of the trade alert
            skip_reason: Reason why the qualified alert didn't trade (e.g., "max_trades_3_reached")
            backtest_run_id: Optional backtest run ID (None for live trading)
        """
        if backtest_run_id:
            await self.execute(
                """
                UPDATE trade_alert_qualifications
                SET trade_skip_reason = $1
                WHERE trade_alert_id = $2 AND backtest_run_id = $3
                """,
                skip_reason,
                alert_id,
                backtest_run_id,
            )
        else:
            await self.execute(
                """
                UPDATE trade_alert_qualifications
                SET trade_skip_reason = $1
                WHERE trade_alert_id = $2 AND backtest_run_id IS NULL
                """,
                skip_reason,
                alert_id,
            )

    async def delete_trade_alerts_by_source(
        self,
        sources: list[str],
        min_ts,
        max_ts,
    ) -> int:
        """
        Delete trade alerts for the given sources within the date range.
        Handles foreign key constraints by deleting related trades and qualifications first.

        Args:
            sources: List of source prefixes (e.g., ['REV', 'MAC'])
            min_ts: Start of date range
            max_ts: End of date range

        Returns:
            Number of trade alerts deleted
        """
        if not sources:
            return 0

        # Extend max_ts to end of day to capture all records
        max_ts_end_of_day = max_ts.replace(hour=23, minute=59, second=59, microsecond=999999)

        # First delete trades that reference qualifications for these alerts
        await self.execute(
            """
            DELETE FROM keryx_trades WHERE trade_alert_qualification_id IN (
                SELECT taq.id FROM trade_alert_qualifications taq
                JOIN trade_alerts ta ON taq.trade_alert_id = ta.id
                WHERE ta.source = ANY($1)
                AND ta.created_at >= $2
                AND ta.created_at <= $3
            )
            """,
            sources,
            min_ts,
            max_ts_end_of_day,
        )

        # Then delete the qualifications
        await self.execute(
            """
            DELETE FROM trade_alert_qualifications WHERE trade_alert_id IN (
                SELECT id FROM trade_alerts
                WHERE source = ANY($1)
                AND created_at >= $2
                AND created_at <= $3
            )
            """,
            sources,
            min_ts,
            max_ts_end_of_day,
        )

        # Finally delete the alerts
        result = await self.execute(
            """
            DELETE FROM trade_alerts
            WHERE source = ANY($1)
            AND created_at >= $2
            AND created_at <= $3
            """,
            sources,
            min_ts,
            max_ts_end_of_day,
        )

        if result and result.startswith("DELETE"):
            try:
                return int(result.split()[1])
            except (IndexError, ValueError):
                return 0
        return 0

    async def delete_trade_alerts_by_source_and_ticker(
        self,
        sources: list[str],
        tickers: list[str],
        min_ts: datetime,
        max_ts: datetime,
    ) -> int:
        """
        Delete trade alerts for the given sources AND tickers within the date range.
        Handles foreign key constraints by deleting related trades and qualifications first.

        IMPORTANT: Both source AND ticker must match. This allows MES and MNQ data
        to coexist for the same source (e.g., REV alerts for both tickers).

        Caller is responsible for normalizing timestamps (e.g., full-day boundaries).

        Args:
            sources: List of source prefixes (e.g., ['REV', 'MAC'])
            tickers: List of tickers (e.g., ['MES', 'MNQ'])
            min_ts: Start of date range (pre-normalized by caller)
            max_ts: End of date range (pre-normalized by caller)

        Returns:
            Number of trade alerts deleted
        """
        if not sources or not tickers:
            return 0

        # First delete trades that reference qualifications for these alerts
        await self.execute(
            """
            DELETE FROM keryx_trades WHERE trade_alert_qualification_id IN (
                SELECT taq.id FROM trade_alert_qualifications taq
                JOIN trade_alerts ta ON taq.trade_alert_id = ta.id
                WHERE ta.source = ANY($1)
                AND ta.ticker = ANY($2)
                AND ta.created_at >= $3
                AND ta.created_at <= $4
            )
            """,
            sources,
            tickers,
            min_ts,
            max_ts,
        )

        # Then delete the qualifications
        await self.execute(
            """
            DELETE FROM trade_alert_qualifications WHERE trade_alert_id IN (
                SELECT id FROM trade_alerts
                WHERE source = ANY($1)
                AND ticker = ANY($2)
                AND created_at >= $3
                AND created_at <= $4
            )
            """,
            sources,
            tickers,
            min_ts,
            max_ts,
        )

        # Finally delete the alerts
        result = await self.execute(
            """
            DELETE FROM trade_alerts
            WHERE source = ANY($1)
            AND ticker = ANY($2)
            AND created_at >= $3
            AND created_at <= $4
            """,
            sources,
            tickers,
            min_ts,
            max_ts,
        )

        if result and result.startswith("DELETE"):
            try:
                return int(result.split()[1])
            except (IndexError, ValueError):
                return 0
        return 0

    async def soft_replace_trade_alerts_for_backfill(
        self,
        sources: list[str],
        tickers: list[str],
        min_ts: datetime,
        max_ts: datetime,
        backfill_history_id: int,
    ) -> int:
        """Soft-replace trade alerts for CSV backfill.

        Marks old alerts as replaced instead of deleting them. Qualifications and
        trades that reference these alerts are left intact — they remain valid for
        their backtest run and are queryable by backtest_run_id.
        """
        if not sources or not tickers:
            return 0

        # Soft-replace: mark alerts as replaced
        result = await self.execute(
            """
            UPDATE trade_alerts SET replaced_by_backfill_id = $5
            WHERE source = ANY($1)
            AND ticker = ANY($2)
            AND created_at >= $3
            AND created_at <= $4
            AND replaced_by_backfill_id IS NULL
            """,
            sources,
            tickers,
            min_ts,
            max_ts,
            backfill_history_id,
        )

        return self.parse_row_count(result)

    async def get_first_alert_time_per_day(
        self,
        start_date: date,
        end_date: date,
        ticker_source_pairs: list[tuple[str, str]],
    ) -> dict[date, "time"]:
        """
        Get first alert timestamp for each day.

        Used for price data optimization - we only need prices from the first
        alert onward, not from market open.

        Args:
            start_date: Start of date range
            end_date: End of date range
            ticker_source_pairs: List of (source, ticker) pairs to check

        Returns:
            Dict mapping dates to the time (PT) of the first alert on that day.
            Days with no alerts are not included.
        """

        if not ticker_source_pairs:
            return {}

        # Build WHERE clause for pairs
        pair_conditions = " OR ".join(
            f"(source = '{source}' AND ticker = '{ticker}')"
            for source, ticker in ticker_source_pairs
        )

        session_start, _ = session_range_utc(start_date)
        _, session_end = session_range_utc(end_date)

        query = f"""
            SELECT
                DATE(created_at AT TIME ZONE 'America/Los_Angeles') as alert_date,
                MIN(created_at AT TIME ZONE 'America/Los_Angeles') as first_alert_time
            FROM trade_alerts
            WHERE created_at >= $1
              AND created_at < $2
              AND replaced_by_backfill_id IS NULL
              AND ({pair_conditions})
            GROUP BY DATE(created_at AT TIME ZONE 'America/Los_Angeles')
        """

        rows = await self.fetch(query, session_start, session_end)

        result: dict[date, time] = {}
        for row in rows:
            alert_date = row["alert_date"]
            first_alert_dt = row["first_alert_time"]
            if first_alert_dt:
                result[alert_date] = first_alert_dt.time()

        return result

    async def count_days_with_alerts(
        self,
        ticker: str,
        source: Optional[str],
        start_date: date,
        end_date: date,
    ) -> int:
        """
        Count distinct days with alerts for a ticker (optionally filtered by source).

        Args:
            ticker: Ticker symbol
            source: Alert source code (if None or empty, counts all sources for ticker)
            start_date: Start of date range
            end_date: End of date range

        Returns:
            Number of distinct days with alerts
        """
        session_start, _ = session_range_utc(start_date)
        _, session_end = session_range_utc(end_date)
        if source:
            count = await self.fetchval(
                """
                SELECT COUNT(DISTINCT DATE(created_at AT TIME ZONE 'America/Los_Angeles'))
                FROM trade_alerts
                WHERE ticker = $1
                  AND source = $2
                  AND created_at >= $3
                  AND created_at < $4
                  AND bias IS NOT NULL
                  AND replaced_by_backfill_id IS NULL
                """,
                ticker,
                source,
                session_start,
                session_end,
            )
        else:
            count = await self.fetchval(
                """
                SELECT COUNT(DISTINCT DATE(created_at AT TIME ZONE 'America/Los_Angeles'))
                FROM trade_alerts
                WHERE ticker = $1
                  AND created_at >= $2
                  AND created_at < $3
                  AND bias IS NOT NULL
                  AND replaced_by_backfill_id IS NULL
                """,
                ticker,
                session_start,
                session_end,
            )
        return count or 0

    async def get_trade_alerts_grouped(
        self,
        start_date: date,
        end_date: date,
    ) -> list[TradeAlertGroupedRow]:
        """
        Get trade alerts grouped by ticker and source.

        Args:
            start_date: Start date (PT)
            end_date: End date (PT)

        Returns:
            List of dicts with ticker, source, count
        """
        session_start, _ = session_range_utc(start_date)
        _, session_end = session_range_utc(end_date)
        return cast(
            list[TradeAlertGroupedRow],
            await self.fetch(
                """
                SELECT ticker, source, COUNT(*) as count
                FROM trade_alerts
                WHERE created_at >= $1
                  AND created_at < $2
                  AND bias IS NOT NULL
                  AND replaced_by_backfill_id IS NULL
                GROUP BY ticker, source
                ORDER BY ticker, source
                """,
                session_start,
                session_end,
            ),
        )

    async def count_days_with_usable_alerts(
        self,
        start_date: date,
        end_date: date,
        usable_pairs: set[tuple[str, str]],
    ) -> int:
        """
        Count distinct days with usable alerts.

        Args:
            start_date: Start date (PT)
            end_date: End date (PT)
            usable_pairs: Set of (source, ticker) pairs that are usable

        Returns:
            Number of distinct days with usable alerts
        """
        if not usable_pairs:
            return 0

        pair_conditions = " OR ".join(
            f"(source = '{src}' AND ticker = '{tkr}')" for src, tkr in usable_pairs
        )

        session_start, _ = session_range_utc(start_date)
        _, session_end = session_range_utc(end_date)
        count = await self.fetchval(
            f"""
            SELECT COUNT(DISTINCT DATE(created_at AT TIME ZONE 'America/Los_Angeles'))
            FROM trade_alerts
            WHERE created_at >= $1
              AND created_at < $2
              AND bias IS NOT NULL
              AND replaced_by_backfill_id IS NULL
              AND ({pair_conditions})
            """,
            session_start,
            session_end,
        )
        return count or 0
