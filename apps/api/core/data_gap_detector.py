"""
Data Gap Detector for Keryx

Detects missing or incomplete historical data required for replay/backtest.
Provides warnings to prevent unreliable test results.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from enum import Enum
from typing import Any, Dict, List, Optional

import asyncpg

from utils.logger import log_info, log_warning


class GapSeverity(str, Enum):
    """Severity levels for data gaps"""

    CRITICAL = "critical"  # Missing required data, blocks testing
    WARNING = "warning"  # Degraded data quality, affects accuracy
    INFO = "info"  # Optional data missing, minimal impact


@dataclass
class DataGap:
    """Represents a detected data gap"""

    gap_type: str  # "alerts", "option_quotes", "price_snapshots", "levels"
    severity: GapSeverity
    date_start: date
    date_end: date
    description: str
    impact: str
    recommendation: str
    count: Optional[int] = None  # Number of missing records (if applicable)


class DataGapDetector:
    """Detects and reports data gaps for replay/backtest sessions"""

    def __init__(self, db_pool: asyncpg.Pool):
        """
        Initialize data gap detector.

        Args:
            db_pool: Database connection pool
        """
        self.db = db_pool

    async def check_alerts_coverage(
        self, start_date: date, end_date: date, ticker: str = "SPX"
    ) -> List[DataGap]:
        """
        Check for missing or sparse alert data.

        Args:
            start_date: Start of date range
            end_date: End of date range
            ticker: Symbol to check (default: SPX)

        Returns:
            List of DataGap objects for missing alerts
        """
        gaps = []

        # Get daily alert counts from trade_alerts
        query = """
            SELECT
                DATE(created_at) as date,
                COUNT(*) as alert_count
            FROM trade_alerts
            WHERE ticker = $1
              AND created_at::date BETWEEN $2 AND $3
            GROUP BY DATE(created_at)
            ORDER BY date
        """

        rows = await self.db.fetch(query, ticker, start_date, end_date)
        dates_with_alerts = {row["date"]: row["alert_count"] for row in rows}

        # Check each date in range
        current = start_date
        while current <= end_date:
            # Skip weekends (markets closed)
            if current.weekday() >= 5:  # Saturday = 5, Sunday = 6
                current += timedelta(days=1)
                continue

            alert_count = dates_with_alerts.get(current, 0)

            if alert_count == 0:
                # Critical: No alerts at all
                gaps.append(
                    DataGap(
                        gap_type="alerts",
                        severity=GapSeverity.CRITICAL,
                        date_start=current,
                        date_end=current,
                        description=f"No alerts found for {current}",
                        impact="Cannot run replay/backtest - no signals to process",
                        recommendation="Ingest alerts via CSV for this date",
                        count=0,
                    )
                )
            elif alert_count < 5:
                # Warning: Very few alerts (possibly incomplete)
                gaps.append(
                    DataGap(
                        gap_type="alerts",
                        severity=GapSeverity.WARNING,
                        date_start=current,
                        date_end=current,
                        description=f"Only {alert_count} alerts for {current} (expected 10-50)",
                        impact="May not represent full trading session",
                        recommendation="Verify CSV ingestion completed successfully",
                        count=alert_count,
                    )
                )

            current += timedelta(days=1)

        # Merge consecutive gaps
        return self._merge_consecutive_gaps(gaps)

    async def check_option_quotes_coverage(
        self, start_date: date, end_date: date, ticker: str = "SPX"
    ) -> List[DataGap]:
        """
        Check for missing option quote data.

        Args:
            start_date: Start of date range
            end_date: End of date range
            ticker: Underlying symbol (default: SPX)

        Returns:
            List of DataGap objects for missing option quotes
        """
        gaps = []

        # Get daily option quote counts
        query = """
            SELECT
                DATE(quote_time) as date,
                COUNT(*) as quote_count,
                COUNT(DISTINCT (strike, option_type)) as unique_contracts
            FROM option_quotes
            WHERE ticker = $1
              AND quote_time::date BETWEEN $2 AND $3
            GROUP BY DATE(quote_time)
            ORDER BY date
        """

        rows = await self.db.fetch(query, ticker, start_date, end_date)
        dates_with_quotes = {
            row["date"]: {"count": row["quote_count"], "contracts": row["unique_contracts"]}
            for row in rows
        }

        # Check each date in range
        current = start_date
        while current <= end_date:
            # Skip weekends
            if current.weekday() >= 5:
                current += timedelta(days=1)
                continue

            quote_data = dates_with_quotes.get(current)

            if not quote_data:
                # Critical: No option quotes
                gaps.append(
                    DataGap(
                        gap_type="option_quotes",
                        severity=GapSeverity.CRITICAL,
                        date_start=current,
                        date_end=current,
                        description=f"No option quotes for {current}",
                        impact="Cannot price options - replay will fail or use fallback pricing",
                        recommendation="Download option data from ThetaData for this date",
                        count=0,
                    )
                )
            elif quote_data["contracts"] < 20:
                # Warning: Very sparse option chain
                gaps.append(
                    DataGap(
                        gap_type="option_quotes",
                        severity=GapSeverity.WARNING,
                        date_start=current,
                        date_end=current,
                        description=f"Only {quote_data['contracts']} option contracts for {current} (expected 100+)",
                        impact="Limited strike selection may affect trade entry",
                        recommendation="Download full option chain from ThetaData",
                        count=quote_data["contracts"],
                    )
                )

            current += timedelta(days=1)

        return self._merge_consecutive_gaps(gaps)

    async def check_price_snapshots_coverage(
        self, start_date: date, end_date: date, ticker: str = "SPX"
    ) -> List[DataGap]:
        """
        Check for missing price snapshot data.

        Args:
            start_date: Start of date range
            end_date: End of date range
            ticker: Symbol to check (default: SPX)

        Returns:
            List of DataGap objects for missing price snapshots
        """
        gaps = []

        # Get daily price snapshot counts (from underlying_prices table)
        query = """
            SELECT
                DATE(created_at) as date,
                COUNT(*) as snapshot_count
            FROM underlying_prices
            WHERE ticker = $1
              AND created_at::date BETWEEN $2 AND $3
            GROUP BY DATE(created_at)
            ORDER BY date
        """

        rows = await self.db.fetch(query, ticker, start_date, end_date)
        dates_with_prices = {row["date"]: row["snapshot_count"] for row in rows}

        # Check each date in range
        current = start_date
        while current <= end_date:
            # Skip weekends
            if current.weekday() >= 5:
                current += timedelta(days=1)
                continue

            snapshot_count = dates_with_prices.get(current, 0)

            if snapshot_count == 0:
                # Info: No price snapshots (affects exit timing accuracy)
                gaps.append(
                    DataGap(
                        gap_type="price_snapshots",
                        severity=GapSeverity.INFO,
                        date_start=current,
                        date_end=current,
                        description=f"No price snapshots for {current}",
                        impact="Exit timing may be less accurate (will use alert prices)",
                        recommendation="Price snapshots captured during live trading only",
                        count=0,
                    )
                )
            elif snapshot_count < 50:
                # Info: Sparse price snapshots (trading session ~6.5 hours, expect ~100+ snapshots)
                gaps.append(
                    DataGap(
                        gap_type="price_snapshots",
                        severity=GapSeverity.INFO,
                        date_start=current,
                        date_end=current,
                        description=f"Only {snapshot_count} price snapshots for {current} (expected 100+)",
                        impact="Exit checking may miss some price movements",
                        recommendation="Normal for historical dates - ensure continuous monitoring for live sessions",
                        count=snapshot_count,
                    )
                )

            current += timedelta(days=1)

        return self._merge_consecutive_gaps(gaps)

    async def check_levels_coverage(
        self, start_date: date, end_date: date, ticker: str = "SPX"
    ) -> List[DataGap]:
        """
        Check for missing indicator levels/zones data.

        Args:
            start_date: Start of date range
            end_date: End of date range
            ticker: Symbol to check (default: SPX)

        Returns:
            List of DataGap objects for missing levels
        """
        gaps = []

        # Get daily levels counts
        query = """
            SELECT
                DATE(created_at) as date,
                COUNT(*) as level_count,
                COUNT(DISTINCT name) as level_types
            FROM levels
            WHERE ticker = $1
              AND created_at::date BETWEEN $2 AND $3
            GROUP BY DATE(created_at)
            ORDER BY date
        """

        rows = await self.db.fetch(query, ticker, start_date, end_date)
        dates_with_levels = {
            row["date"]: {"count": row["level_count"], "types": row["level_types"]} for row in rows
        }

        # Check each date in range
        current = start_date
        while current <= end_date:
            # Skip weekends
            if current.weekday() >= 5:
                current += timedelta(days=1)
                continue

            level_data = dates_with_levels.get(current)

            if not level_data:
                # Info: No levels (affects qualification but not critical)
                gaps.append(
                    DataGap(
                        gap_type="levels",
                        severity=GapSeverity.INFO,
                        date_start=current,
                        date_end=current,
                        description=f"No indicator levels for {current}",
                        impact="Signal qualification may differ from live (no KDLI/MPKL context)",
                        recommendation="Ingest levels via CSV if testing qualification logic",
                        count=0,
                    )
                )

            current += timedelta(days=1)

        return self._merge_consecutive_gaps(gaps)

    async def generate_gap_report(
        self, start_date: date, end_date: date, ticker: str = "SPX"
    ) -> Dict[str, Any]:
        """
        Generate comprehensive data gap report for date range.

        Args:
            start_date: Start of date range
            end_date: End of date range
            ticker: Symbol to check (default: SPX)

        Returns:
            Dict with gap report and summary statistics
        """
        log_info(f"Checking data coverage for {ticker} from {start_date} to {end_date}")

        # Check all data types in parallel
        alerts_gaps, quotes_gaps, prices_gaps, levels_gaps = await asyncio.gather(
            self.check_alerts_coverage(start_date, end_date, ticker),
            self.check_option_quotes_coverage(start_date, end_date, ticker),
            self.check_price_snapshots_coverage(start_date, end_date, ticker),
            self.check_levels_coverage(start_date, end_date, ticker),
        )

        all_gaps = alerts_gaps + quotes_gaps + prices_gaps + levels_gaps

        # Count by severity
        critical_count = sum(1 for g in all_gaps if g.severity == GapSeverity.CRITICAL)
        warning_count = sum(1 for g in all_gaps if g.severity == GapSeverity.WARNING)
        info_count = sum(1 for g in all_gaps if g.severity == GapSeverity.INFO)

        # Determine overall status
        if critical_count > 0:
            status = "blocked"
            message = f"Cannot proceed: {critical_count} critical data gaps found"
        elif warning_count > 0:
            status = "warning"
            message = f"Can proceed with caution: {warning_count} data quality warnings"
        else:
            status = "ok"
            message = "All required data available"

        report = {
            "status": status,
            "message": message,
            "date_range": {
                "start": start_date.isoformat(),
                "end": end_date.isoformat(),
            },
            "summary": {
                "total_gaps": len(all_gaps),
                "critical": critical_count,
                "warning": warning_count,
                "info": info_count,
            },
            "gaps": {
                "alerts": [self._gap_to_dict(g) for g in alerts_gaps],
                "option_quotes": [self._gap_to_dict(g) for g in quotes_gaps],
                "price_snapshots": [self._gap_to_dict(g) for g in prices_gaps],
                "levels": [self._gap_to_dict(g) for g in levels_gaps],
            },
        }

        # Log warnings
        if critical_count > 0:
            log_warning(f"Data gap check BLOCKED: {critical_count} critical gaps")
        elif warning_count > 0:
            log_warning(f"Data gap check WARNING: {warning_count} quality issues")
        else:
            log_info("Data gap check passed: all required data available")

        return report

    def _merge_consecutive_gaps(self, gaps: List[DataGap]) -> List[DataGap]:
        """
        Merge consecutive gaps of same type and severity into ranges.

        Args:
            gaps: List of individual DataGap objects

        Returns:
            List of merged DataGap objects
        """
        if not gaps:
            return []

        # Sort by date and type
        sorted_gaps = sorted(gaps, key=lambda g: (g.gap_type, g.severity, g.date_start))

        merged = []
        current_gap = sorted_gaps[0]

        for next_gap in sorted_gaps[1:]:
            # Check if gaps can be merged
            if (
                next_gap.gap_type == current_gap.gap_type
                and next_gap.severity == current_gap.severity
                and next_gap.date_start == current_gap.date_end + timedelta(days=1)
            ):
                # Extend current gap
                current_gap = DataGap(
                    gap_type=current_gap.gap_type,
                    severity=current_gap.severity,
                    date_start=current_gap.date_start,
                    date_end=next_gap.date_end,
                    description=f"{current_gap.gap_type.replace('_', ' ').title()} missing from {current_gap.date_start} to {next_gap.date_end}",
                    impact=current_gap.impact,
                    recommendation=current_gap.recommendation,
                    count=None,  # Count not meaningful for ranges
                )
            else:
                # Save current gap and start new one
                merged.append(current_gap)
                current_gap = next_gap

        # Don't forget the last gap
        merged.append(current_gap)

        return merged

    def _gap_to_dict(self, gap: DataGap) -> Dict[str, Any]:
        """Convert DataGap to dictionary for JSON serialization"""
        return {
            "gap_type": gap.gap_type,
            "severity": gap.severity.value,
            "date_start": gap.date_start.isoformat(),
            "date_end": gap.date_end.isoformat(),
            "description": gap.description,
            "impact": gap.impact,
            "recommendation": gap.recommendation,
            "count": gap.count,
        }


# Import asyncio for parallel gap checking
import asyncio
