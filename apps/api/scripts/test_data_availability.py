#!/usr/bin/env python3
"""
Test script for data availability checker against production database.

Usage:
    python scripts/test_data_availability.py --ticker MES1 --start 2025-01-10 --end 2025-01-15

Or with a profile name:
    python scripts/test_data_availability.py --profile "Default Profile" --start 2025-01-10 --end 2025-01-15
"""

import argparse
import asyncio
import sys
from datetime import date, datetime

import asyncpg

# Add parent directory to path for imports
sys.path.insert(0, "/path/to/Projects/keryx/apps/api")

from services.data_availability import (
    check_backtest_requirements,
    estimate_backfill_time,
)


def parse_date(s: str) -> date:
    """Parse YYYY-MM-DD date string."""
    return datetime.strptime(s, "%Y-%m-%d").date()


def progress_callback(msg: str, pct: int) -> None:
    """Print progress updates."""
    bar_width = 30
    filled = int(bar_width * pct / 100)
    bar = "█" * filled + "░" * (bar_width - filled)
    print(f"\r[{bar}] {pct:3d}% | {msg[:60]:<60}", end="", flush=True)
    if pct == 100:
        print()  # Newline at end


async def test_with_ticker(ticker: str, start: date, end: date) -> None:
    """Test availability for a simple ticker-only profile."""
    profile_settings = {
        "position": {"ticker": ticker},
        "management": {},
    }

    # Estimate time
    est_seconds = estimate_backfill_time(start, end, ticker)
    print(f"\nChecking {ticker} from {start} to {end}")
    print(f"Estimated time: ~{est_seconds} seconds\n")

    # Connect to prod database
    conn = await asyncpg.connect(
        host="localhost",
        port=5440,
        database="keryx",
        user="keryx",
        password="keryx_dev",
    )

    try:
        report = await check_backtest_requirements(
            db_pool=conn,
            profile_name=f"Test: {ticker}",
            profile_settings=profile_settings,
            date_range=(start, end),
            on_progress=progress_callback,
        )

        print("\n" + "=" * 60)
        print(report.summary)
        print("=" * 60)

    finally:
        await conn.close()


async def test_with_profile(profile_name: str, start: date, end: date) -> None:
    """Test availability using an existing profile from the database."""
    # Connect to prod database
    conn = await asyncpg.connect(
        host="localhost",
        port=5440,
        database="keryx",
        user="keryx",
        password="keryx_dev",
    )

    try:
        # Fetch profile
        row = await conn.fetchrow(
            "SELECT settings FROM trading_profiles WHERE name = $1",
            profile_name,
        )

        if not row:
            print(f"Profile not found: {profile_name}")
            return

        import json

        profile_settings = (
            json.loads(row["settings"]) if isinstance(row["settings"], str) else row["settings"]
        )

        # Estimate time
        profile_ticker = profile_settings.get("position", {}).get("ticker")
        if not profile_ticker:
            print(f"Profile '{profile_name}' has no ticker configured")
            return
        est_seconds = estimate_backfill_time(start, end, profile_ticker)
        print(f"\nChecking profile '{profile_name}' from {start} to {end}")
        print(f"Estimated time: ~{est_seconds} seconds\n")

        report = await check_backtest_requirements(
            db_pool=conn,
            profile_name=profile_name,
            profile_settings=profile_settings,
            date_range=(start, end),
            on_progress=progress_callback,
        )

        print("\n" + "=" * 60)
        print(report.summary)
        print("=" * 60)

    finally:
        await conn.close()


def main():
    parser = argparse.ArgumentParser(description="Test data availability checker")
    parser.add_argument("--ticker", type=str, help="Ticker to check (e.g., MES1, SPX)")
    parser.add_argument("--profile", type=str, help="Profile name to check")
    parser.add_argument("--start", type=str, required=True, help="Start date (YYYY-MM-DD)")
    parser.add_argument("--end", type=str, required=True, help="End date (YYYY-MM-DD)")

    args = parser.parse_args()

    if not args.ticker and not args.profile:
        parser.error("Must specify either --ticker or --profile")

    start = parse_date(args.start)
    end = parse_date(args.end)

    if args.profile:
        asyncio.run(test_with_profile(args.profile, start, end))
    else:
        asyncio.run(test_with_ticker(args.ticker, start, end))


if __name__ == "__main__":
    main()
