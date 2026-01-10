"""
Alert Repository

Handles all database operations for trade alerts, level alerts, confidence records,
price levels, zones, and gaps.
"""

from datetime import date
from decimal import Decimal
from typing import List, Optional
from uuid import UUID

import pytz

from utils.logger import log_debug, log_info

from .base import BaseRepository


class AlertRepository(BaseRepository):
    """Repository for alert data access."""

    async def get_trade_alerts(
        self,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> List[dict]:
        """
        Get trade alerts with optional date filtering.
        Includes confidence/qualification data if available.

        Args:
            start_date: Optional start date filter (PT timezone)
            end_date: Optional end date filter (PT timezone)
            limit: Maximum number of results
            offset: Number of results to skip

        Returns:
            List of trade alert dicts with confidence info
        """
        # Build date range conditions
        date_conditions, params, param_idx = self.build_date_range_conditions(
            "a.created_at", start_date, end_date, param_idx=1
        )
        where_clause = f"WHERE {' AND '.join(date_conditions)}" if date_conditions else ""

        # Use DISTINCT ON to get only ONE confidence record per alert
        # Ordered by c.created_at ASC to get the FIRST (live) confidence, not backtest re-qualifications
        # Use a subquery to check if ANY pending trade with approval_required exists for this alert
        query = f"""
            SELECT DISTINCT ON (a.id)
                a.id,
                a.created_at as timestamp,
                a.ticker,
                a.source,
                a.direction,
                a.price,
                a.tv_alert_message,
                a.icons,
                a.traded,
                c.id as trade_alert_confidence_id,
                c.raw_score,
                c.qualified_score,
                c.qualification_details,
                c.qualification_trace,
                EXISTS (
                    SELECT 1 FROM trades t2
                    JOIN trade_alert_confidences c2 ON t2.trade_alert_confidence_id = c2.id
                    WHERE c2.alert_id = a.id AND t2.status = 'pending' AND t2.approval_required = true
                ) as trade_approval_required
            FROM trade_alerts a
            LEFT JOIN trade_alert_confidences c ON c.alert_id = a.id
            {where_clause}
            ORDER BY a.id, c.created_at ASC NULLS LAST
        """
        # Wrap in subquery to apply desired final ordering
        query = f"""
            SELECT * FROM ({query}) sub
            ORDER BY timestamp DESC
            LIMIT ${param_idx} OFFSET ${param_idx + 1}
        """

        params.extend([limit, offset])
        return await self.fetch(query, *params)

    async def get_level_alerts(
        self,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> List[dict]:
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
        # Build date range conditions
        date_conditions, params, param_idx = self.build_date_range_conditions(
            "a.created_at", start_date, end_date, param_idx=1
        )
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
        return await self.fetch(query, *params)

    async def get_indicator_versions(self, source: str = "REV") -> List[dict]:
        """
        Get alert counts by source.

        Args:
            source: Alert source to filter by

        Returns:
            List with source and count
        """
        query = """
            SELECT
                source,
                COUNT(*) as count
            FROM trade_alerts
            WHERE source = $1
            GROUP BY source
        """
        return await self.fetch(query, source)

    async def get_skipped_alerts(self, limit: int = 100, offset: int = 0) -> List[dict]:
        """
        Get trade alerts that were skipped by qualification.

        Returns alerts with confidence records where action = 'skip',
        including the full qualification details showing why they were skipped.

        Args:
            limit: Maximum number of results
            offset: Number of results to skip

        Returns:
            List of skipped alerts with qualification details
        """
        query = """
            SELECT
                a.id,
                a.created_at as timestamp,
                a.ticker,
                a.source,
                a.tv_alert_message,
                a.direction,
                a.price,
                c.id as trade_alert_confidence_id,
                c.raw_score,
                c.qualified_score,
                c.qualification_details,
                c.created_at as qualification_timestamp
            FROM trade_alerts a
            INNER JOIN trade_alert_confidences c ON c.alert_id = a.id
            WHERE c.qualification_details->>'action' = 'skip'
            ORDER BY a.created_at DESC
            LIMIT $1 OFFSET $2
        """
        return await self.fetch(query, limit, offset)

    async def get_alert_by_id(self, alert_id: UUID) -> Optional[dict]:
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
                a.direction,
                a.price,
                a.tv_alert_message,
                a.icons,
                a.traded,
                c.id as trade_alert_confidence_id,
                c.raw_score as confidence,
                c.qualified_score
            FROM trade_alerts a
            LEFT JOIN trade_alert_confidences c ON c.alert_id = a.id
            WHERE a.id = $1
        """
        return await self.fetchrow(query, alert_id)

    async def mark_alert_traded(self, alert_id: UUID) -> bool:
        """
        Mark an alert as having triggered a trade.

        Args:
            alert_id: The alert ID to mark

        Returns:
            True if alert was found and updated
        """
        result = await self.execute("UPDATE trade_alerts SET traded = TRUE WHERE id = $1", alert_id)
        return result == "UPDATE 1"

    # =========================================================================
    # Storage Methods (moved from TradeManager)
    # =========================================================================

    async def store_trade_alert(self, alert: dict, timezone: str = "America/Los_Angeles") -> UUID:
        """
        Store trade alert (actionable signal) with deduplication.

        Note: The confidence value is stored in trade_alert_confidences.raw_score,
        not in this table. This method only stores the alert metadata.

        Args:
            alert: dict with ticker, source, direction, price, message, icons, timestamp
            timezone: Timezone for timestamp parsing

        Returns:
            UUID of trade_alert record
        """
        tz = pytz.timezone(timezone)
        ticker = alert.get("ticker")
        message = alert.get("message", "")
        price = Decimal(str(alert["price"])) if alert.get("price") else None
        direction = alert.get("direction")

        # Parse custom timestamp if provided (ISO format string)
        custom_timestamp = None
        if alert.get("timestamp"):
            from datetime import datetime as dt

            try:
                # Try standard fromisoformat first (handles ISO format)
                ts = alert["timestamp"]
                # Handle some common variations
                if ts.endswith("Z"):
                    ts = ts[:-1] + "+00:00"
                custom_timestamp = dt.fromisoformat(ts)
                if custom_timestamp.tzinfo is None:
                    custom_timestamp = tz.localize(custom_timestamp)
            except Exception as e:
                log_debug(f"Failed to parse custom timestamp: {e}")

        # Check for recent duplicate (within last 60 seconds)
        existing = await self.fetchrow(
            """
            SELECT id
            FROM trade_alerts
            WHERE ticker = $1
            AND price = $2
            AND direction = $3
            AND created_at > NOW() - INTERVAL '60 seconds'
            ORDER BY created_at DESC
            LIMIT 1
        """,
            ticker,
            price,
            direction,
        )

        if existing:
            log_debug(f"Duplicate trade alert detected, using existing ID: {existing['id']}")
            return existing["id"]

        # No recent duplicate found, insert new trade alert
        if custom_timestamp:
            row = await self.fetchrow(
                """
                INSERT INTO trade_alerts (created_at, ticker, source, direction, price, tv_alert_message, icons)
                VALUES ($1, $2, $3, $4, $5, $6, $7)
                RETURNING id
            """,
                custom_timestamp,
                ticker,
                alert.get("source", "REV"),
                direction,
                price,
                message,
                alert.get("icons"),
            )
        else:
            row = await self.fetchrow(
                """
                INSERT INTO trade_alerts (ticker, source, direction, price, tv_alert_message, icons)
                VALUES ($1, $2, $3, $4, $5, $6)
                RETURNING id
            """,
                ticker,
                alert.get("source", "REV"),
                direction,
                price,
                message,
                alert.get("icons"),
            )
        return row["id"]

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
        icons: str = None,
    ) -> UUID:
        """
        Store level proximity alert.

        Args:
            ticker: Ticker symbol (SPX, MES1, etc.)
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
        return row["id"]

    async def store_confidence(self, alert_id: UUID, raw_score: int, qualification_result) -> UUID:
        """
        Store or update confidence record with raw and qualified scores.

        Uses UPSERT to update existing confidence if one exists for the alert.
        This prevents duplicate confidence records during reprocessing.

        Args:
            alert_id: Alert UUID
            raw_score: Original confidence from indicator
            qualification_result: TradeAlertQualificationResult object

        Returns:
            UUID of confidence record (created or updated)
        """
        import json

        qualified_score = qualification_result.confidence

        # Build qualification_details JSONB
        details = {
            "action": qualification_result.action,
            "skip_reason": qualification_result.skip_reason,
            "tags": qualification_result.tags,
            "stop_loss_pct": float(qualification_result.stop_loss_pct)
            if qualification_result.stop_loss_pct
            else None,
            "profit_target_pct": float(qualification_result.profit_target_pct)
            if qualification_result.profit_target_pct
            else None,
            "nearest_support": qualification_result.nearest_support,
            "nearest_resistance": qualification_result.nearest_resistance,
            "confluence_count": qualification_result.confluence_count,
            "directional_bias": qualification_result.directional_bias,
        }

        # Extract qualification trace if available
        qualification_trace = qualification_result.qualification_trace

        row = await self.fetchrow(
            """
            INSERT INTO trade_alert_confidences (alert_id, raw_score, qualified_score, qualification_details, qualification_trace)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (alert_id) DO UPDATE SET
                raw_score = EXCLUDED.raw_score,
                qualified_score = EXCLUDED.qualified_score,
                qualification_details = EXCLUDED.qualification_details,
                qualification_trace = EXCLUDED.qualification_trace,
                created_at = now()
            RETURNING id
        """,
            alert_id,
            raw_score,
            qualified_score,
            json.dumps(details),
            json.dumps(qualification_trace) if qualification_trace else None,
        )

        return row["id"]

    async def get_confidence_score(self, confidence_id: UUID) -> Optional[int]:
        """
        Get the qualified score from a confidence record.

        Args:
            confidence_id: Confidence record UUID

        Returns:
            Qualified score or None if not found
        """
        row = await self.fetchrow(
            "SELECT qualified_score FROM trade_alert_confidences WHERE id = $1", confidence_id
        )
        return row["qualified_score"] if row else None

    async def store_level(
        self,
        ticker: str,
        name: str,
        price: float,
        source: str = None,
        display_name: str = None,
        tv_alert_message: str = None,
    ) -> None:
        """
        Store a level snapshot only if value changed.

        Args:
            ticker: Ticker symbol
            name: Level name (vwap, poc, etc.)
            price: Level price
            source: Source indicator
            display_name: Display name for UI
            tv_alert_message: Original TradingView alert message
        """
        last = await self.fetchrow(
            """
            SELECT price FROM levels
            WHERE ticker = $1 AND name = $2
            ORDER BY created_at DESC LIMIT 1
        """,
            ticker,
            name,
        )

        if last and float(last["price"]) == price:
            return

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
        source: str = None,
        tv_alert_message: str = None,
    ) -> None:
        """
        Store a new FVG zone if it doesn't already exist.

        Args:
            ticker: Ticker symbol
            zone_type: Zone type (bull_fvg, bear_fvg, etc.)
            top: Top price of zone
            bottom: Bottom price of zone
            source: Source indicator
            tv_alert_message: Original TradingView alert message
        """
        if "bull" in zone_type:
            zone_name = "demand"
        elif "bear" in zone_type:
            zone_name = "supply"
        else:
            zone_name = zone_type

        existing = await self.fetchrow(
            """
            SELECT id FROM zones
            WHERE ticker = $1 AND name = $2
              AND ABS(top_price - $3) < 0.25
              AND ABS(bottom_price - $4) < 0.25
              AND invalidated_at IS NULL
        """,
            ticker,
            zone_name,
            top,
            bottom,
        )

        if existing:
            return

        await self.execute(
            """
            INSERT INTO zones (ticker, name, top_price, bottom_price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5)
        """,
            ticker,
            zone_name,
            Decimal(str(top)),
            Decimal(str(bottom)),
            tv_alert_message,
        )

    async def check_zone_fills(self, ticker: str, price: float) -> List[dict]:
        """
        Check if price has tapped any open zones and mark them filled.

        Args:
            ticker: Ticker symbol
            price: Current price

        Returns:
            List of filled zone records
        """
        filled_zones = await self.fetch(
            """
            UPDATE zones
            SET invalidated_at = NOW()
            WHERE ticker = $1
              AND invalidated_at IS NULL
              AND $2 BETWEEN bottom_price AND top_price
            RETURNING *
        """,
            ticker,
            Decimal(str(price)),
        )

        return [dict(z) for z in filled_zones]

    async def store_gap(
        self,
        ticker: str,
        distance: float,
        direction: str,
        fill_price: float,
        tv_alert_message: str = None,
    ) -> None:
        """
        Store gap information, clearing any previous unfilled gaps for this ticker.

        Args:
            ticker: Ticker symbol
            distance: Gap distance in points
            direction: Gap direction (up, down)
            fill_price: Price where gap would be filled
            tv_alert_message: Original TradingView alert message
        """
        # Mark any existing unfilled gaps as filled (new RTH day started)
        await self.execute(
            """
            UPDATE gaps
            SET filled_at = NOW()
            WHERE ticker = $1 AND filled_at IS NULL
        """,
            ticker,
        )

        # Insert new gap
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

    async def check_gap_fill(self, ticker: str, price: float) -> List[dict]:
        """
        Check if price has filled any open gaps and mark them filled.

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
              AND (
                (direction = 'up' AND $2 <= fill_price) OR
                (direction = 'down' AND $2 >= fill_price)
              )
            RETURNING *
        """,
            ticker,
            Decimal(str(price)),
        )

        for gap in filled_gaps:
            log_info(
                f"Gap filled: {ticker} {gap['direction']} gap of {gap['distance']:.2f} pts filled @ {price:.2f}"
            )

        return [dict(g) for g in filled_gaps]

    async def get_confidence_with_alert(self, alert_id: UUID) -> Optional[dict]:
        """
        Get confidence record with associated alert data.

        Args:
            alert_id: UUID of the trade alert

        Returns:
            Dict with confidence and alert fields, or None if not found
        """
        row = await self.fetchrow(
            """
            SELECT
                c.*,
                a.ticker,
                a.direction,
                a.tv_alert_message,
                a.price,
                a.created_at
            FROM trade_alert_confidences c
            JOIN trade_alerts a ON c.alert_id = a.id
            WHERE a.id = $1
            """,
            alert_id,
        )
        return dict(row) if row else None

    async def update_qualification_trace(self, alert_id: UUID, trace: str) -> None:
        """
        Update the qualification trace for an alert's confidence record.

        Args:
            alert_id: UUID of the trade alert
            trace: JSON string of the qualification trace
        """
        await self.execute(
            """
            UPDATE trade_alert_confidences
            SET qualification_trace = $1
            WHERE alert_id = $2
            """,
            trace,
            alert_id,
        )
