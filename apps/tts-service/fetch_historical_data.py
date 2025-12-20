"""
Historical Data Fetcher for Replay Mode

Fetches option quotes from ThetaData for past trading sessions and stores them
in the database for replay mode testing.

Usage:
    python fetch_historical_data.py --start "2024-12-15 09:30" --end "2024-12-15 16:00"
"""

import asyncio
import asyncpg
from datetime import datetime, timedelta
from decimal import Decimal
import argparse
from typing import List, Dict
from thetadata_client import get_theta_client, close_theta_client
from logger import log_info, log_error, log_warning


async def fetch_and_store_option_quotes(
    db_pool: asyncpg.Pool,
    start_time: datetime,
    end_time: datetime
):
    """
    Fetch historical option quotes for all trades in a time range.

    Args:
        db_pool: Database connection pool
        start_time: Start of time range
        end_time: End of time range
    """
    theta_client = get_theta_client()

    # Check Theta Terminal health
    if not await theta_client.health_check():
        log_error("Theta Terminal is not running or not accessible")
        log_error("Make sure 'docker-compose up theta-terminal' is running")
        return

    log_info(f"Fetching historical data from {start_time} to {end_time}")

    # Get all trades in this time range
    trades = await db_pool.fetch("""
        SELECT
            id,
            ticker,
            option_type,
            strike,
            opened_at,
            closed_at,
            entry_price as underlying_entry,
            exit_price as underlying_exit
        FROM trades
        WHERE opened_at BETWEEN $1 AND $2
        ORDER BY opened_at
    """, start_time, end_time)

    log_info(f"Found {len(trades)} trades to fetch option data for")

    total_quotes = 0

    for trade in trades:
        trade_id = trade['id']
        ticker = trade['ticker']
        option_type = trade['option_type']
        strike = float(trade['strike'])
        opened_at = trade['opened_at']
        closed_at = trade['closed_at'] or end_time

        # Determine expiration (assume same-day for now, can be enhanced)
        expiration = opened_at.date()

        log_info(f"Fetching quotes for trade {trade_id}: {ticker} {strike} {option_type} {expiration}")

        try:
            # Fetch quotes for the entire trade lifetime
            quotes = await theta_client.get_option_quotes(
                root=ticker,
                expiration=expiration,
                strike=strike,
                right=option_type[0].upper(),  # 'call' -> 'C', 'put' -> 'P'
                start_date=opened_at.date(),
                end_date=closed_at.date(),
                interval_ms=60000  # 1-minute intervals
            )

            if not quotes:
                log_warning(f"No quotes found for trade {trade_id}")
                continue

            # Store quotes in option_quotes table
            stored = 0
            for quote in quotes:
                # Reconstruct timestamp from date and ms_of_day
                quote_date = datetime.strptime(str(quote['date']), "%Y%m%d")
                ms_of_day = quote['ms_of_day']
                timestamp = quote_date + timedelta(milliseconds=ms_of_day)

                # Skip if outside trade window
                if timestamp < opened_at or timestamp > closed_at:
                    continue

                # Insert quote
                await db_pool.execute("""
                    INSERT INTO option_quotes (
                        timestamp,
                        symbol,
                        option_type,
                        strike,
                        underlying_price,
                        bid,
                        ask,
                        mid
                    )
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                    ON CONFLICT DO NOTHING
                """,
                    timestamp,
                    theta_client.format_option_symbol(ticker, expiration, strike, option_type[0]),
                    option_type.upper(),
                    Decimal(str(strike)),
                    Decimal(str(trade['underlying_entry'])),  # Approximate
                    Decimal(str(quote['bid'])) if quote['bid'] else None,
                    Decimal(str(quote['ask'])) if quote['ask'] else None,
                    Decimal(str(quote['mid'])) if quote['mid'] else None
                )
                stored += 1

            total_quotes += stored
            log_info(f"Stored {stored} quotes for trade {trade_id}")

        except Exception as e:
            log_error(f"Error fetching quotes for trade {trade_id}: {e}")
            continue

    log_info(f"Historical data fetch complete: {total_quotes} total quotes stored")

    await close_theta_client()


async def main():
    parser = argparse.ArgumentParser(description="Fetch historical option data for replay mode")
    parser.add_argument("--start", required=True, help="Start datetime (YYYY-MM-DD HH:MM)")
    parser.add_argument("--end", required=True, help="End datetime (YYYY-MM-DD HH:MM)")
    parser.add_argument("--db-url", default="postgresql://keryx:keryx_dev@localhost:5440/keryx",
                        help="Database URL")

    args = parser.parse_args()

    # Parse datetimes
    start_time = datetime.strptime(args.start, "%Y-%m-%d %H:%M")
    end_time = datetime.strptime(args.end, "%Y-%m-%d %H:%M")

    # Connect to database
    log_info(f"Connecting to database: {args.db_url}")
    db_pool = await asyncpg.create_pool(args.db_url)

    try:
        await fetch_and_store_option_quotes(db_pool, start_time, end_time)
    finally:
        await db_pool.close()


if __name__ == "__main__":
    asyncio.run(main())
