"""
Backfill Validator — checks data alignment before backtests.

Validates that CSV backfill data is fresh (post-rollover) and covers
the requested backtest date range. Returns warnings if data may be
misaligned due to contract rollover frame mismatches.
"""

from datetime import date
from typing import Optional, cast

from repositories.backfill_history import BackfillHistoryRepository
from repositories.contract_rollovers import ContractRolloverRepository
from utils.logger import log_warning

# Sources that require CSV backfill (TV-dependent, not computed locally)
BACKFILL_REQUIRED_SOURCES = ["KDL", "VPL", "RVW", "2DVW", "MA"]
# Zone sources tracked separately (from 1H chart, deeper history)
ZONE_SOURCES = ["FVGNEW"]
# Trade alert sources (backfilled for backtesting). NWC is excluded — it is
# informational TTS-only and never opens trades, so it is not backtested.
TRADE_ALERT_SOURCES = ["FVGREV", "BBREV_CROSS"]


async def validate_backfill_for_backtest(
    db_pool,
    ticker: str,
    backtest_start: date,
    backtest_end: date,
) -> list[str]:
    """Check backfill freshness and coverage for a backtest run.

    Returns a list of warning strings. Empty list = all clear.

    Checks:
    1. Has a backfill been done after the most recent rollover?
    2. Does the backfill date range cover the requested backtest dates?
    """
    warnings: list[str] = []

    try:
        roll_repo = ContractRolloverRepository(db_pool)
        backfill_repo = BackfillHistoryRepository(db_pool)

        # Find the most recent detected rollover for this ticker
        latest_roll = await roll_repo.get_current_roll(ticker)

        latest_roll_date: Optional[date] = None
        if latest_roll:
            latest_roll_date = cast(date, latest_roll["roll_date"])

        # Check each required source
        all_sources = BACKFILL_REQUIRED_SOURCES + TRADE_ALERT_SOURCES
        for source in all_sources:
            latest_backfill = await backfill_repo.get_latest(ticker, source)

            if not latest_backfill:
                warnings.append(f"No backfill history for {source}/{ticker}")
                continue

            bf_start = cast(date, latest_backfill["data_range_start"])
            bf_at = latest_backfill["backfilled_at"]

            # Check 1: Was backfill done after the latest rollover?
            if latest_roll_date and latest_roll and bf_at:
                from datetime import datetime as _dt

                roll_detected = cast(_dt, latest_roll["detected_at"])
                bf_at_dt = cast(_dt, bf_at)
                if roll_detected and bf_at_dt < roll_detected:
                    warnings.append(
                        f"{source}/{ticker}: backfill ({bf_at_dt.date()}) predates "
                        f"rollover ({latest_roll_date})"
                    )

            # Check 2: Does backfill cover the backtest date range?
            if backtest_start < bf_start:
                gap_days = (bf_start - backtest_start).days
                warnings.append(
                    f"{source}/{ticker}: backfill starts {bf_start}, "
                    f"backtest starts {backtest_start} — {gap_days} days uncovered"
                )

        if warnings:
            for w in warnings:
                log_warning(f"Backfill validation: {w}")
    except Exception as e:
        # Don't block backtests if validation itself fails (e.g., table doesn't exist yet)
        log_warning(f"Backfill validation skipped: {e}")

    return warnings
