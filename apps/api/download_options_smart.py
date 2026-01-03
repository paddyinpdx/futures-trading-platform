#!/usr/bin/env python3
"""
Smart options downloader - calculates dynamic strike ranges based on actual price movement

For each trading day:
1. Queries min/max underlying price from price_snapshots
2. Calculates appropriate strike range with buffer
3. Downloads only relevant options

Usage:
    python download_options_smart.py --ticker SPX --start 2024-12-09 --end 2024-12-20
    python download_options_smart.py --ticker SPY --start 2024-12-09
"""

import argparse
import asyncio
import asyncpg
from datetime import datetime, date, timedelta
import sys
from download_options_bulk import OptionsDownloader


# Buffer configuration (points to add beyond day's high/low)
BUFFERS = {
    'SPX': 50,   # ±50 points for SPX
    'SPXW': 50,
    'SPY': 5,    # ±5 points for SPY
}

# Strike width
STRIKE_WIDTHS = {
    'SPX': 5,
    'SPXW': 5,
    'SPY': 1,
}


async def get_trading_dates(db_pool, ticker: str, start_date: date, end_date: date):
    """Get all trading dates with underlying data"""
    rows = await db_pool.fetch("""
        SELECT DISTINCT DATE(timestamp) as trade_date
        FROM price_snapshots
        WHERE ticker = $1
        AND DATE(timestamp) BETWEEN $2 AND $3
        ORDER BY trade_date
    """, ticker, start_date, end_date)

    return [row['trade_date'] for row in rows]


async def get_price_range(db_pool, ticker: str, trade_date: date):
    """Get min/max price for a trading day"""
    row = await db_pool.fetchrow("""
        SELECT
            MIN(price) as low,
            MAX(price) as high
        FROM price_snapshots
        WHERE ticker = $1
        AND DATE(timestamp) = $2
    """, ticker, trade_date)

    if not row:
        return None, None

    return float(row['low']), float(row['high'])


def calculate_strike_range(low: float, high: float, ticker: str):
    """Calculate strike range with buffer"""
    buffer = BUFFERS.get(ticker, 50)
    strike_width = STRIKE_WIDTHS.get(ticker, 5)

    # Add buffer
    strike_min = low - buffer
    strike_max = high + buffer

    # Round to strike width
    strike_min = int(strike_min // strike_width * strike_width)
    strike_max = int(strike_max // strike_width * strike_width) + strike_width

    return strike_min, strike_max


async def download_all_dates(
    ticker: str,
    start_date: date,
    end_date: date,
    db_url: str,
    theta_url: str
):
    """Download options for all dates with smart strike ranges"""

    # Connect to database
    db_pool = await asyncpg.create_pool(
        db_url,
        min_size=1,
        max_size=5,
        command_timeout=60
    )

    try:
        # Get all trading dates
        print(f"\n{'='*60}")
        print(f"SMART OPTIONS DOWNLOAD")
        print(f"{'='*60}")
        print(f"Ticker:       {ticker}")
        print(f"Date range:   {start_date} to {end_date}")
        print(f"Theta URL:    {theta_url}")
        print(f"Database:     {db_url}")
        print(f"{'='*60}\n")

        trading_dates = await get_trading_dates(db_pool, ticker, start_date, end_date)

        if not trading_dates:
            print(f"✗ No trading dates found for {ticker} in range")
            return

        print(f"Found {len(trading_dates)} trading dates\n")

        total_stats = {
            'dates_processed': 0,
            'dates_skipped': 0,
            'total_contracts': 0,
            'total_quotes': 0,
            'errors': 0
        }

        # Process each date
        for i, trade_date in enumerate(trading_dates, 1):
            print(f"\n{'='*60}")
            print(f"[{i}/{len(trading_dates)}] Processing {trade_date}")
            print(f"{'='*60}")

            # Get price range for this date
            low, high = await get_price_range(db_pool, ticker, trade_date)

            if low is None or high is None:
                print(f"✗ No price data for {trade_date}, skipping")
                total_stats['dates_skipped'] += 1
                continue

            # Calculate strike range
            strike_min, strike_max = calculate_strike_range(low, high, ticker)

            print(f"Price range:  ${low:.2f} - ${high:.2f}")
            print(f"Strike range: {strike_min} - {strike_max}")
            print(f"Buffer:       ±{BUFFERS.get(ticker, 50)} points\n")

            # Download options for this date/range
            downloader = OptionsDownloader(db_pool, theta_url)

            try:
                await downloader.download_strike_range(
                    ticker,
                    trade_date,
                    strike_min,
                    strike_max
                )

                total_stats['dates_processed'] += 1
                total_stats['total_contracts'] += downloader.stats['contracts_processed']
                total_stats['total_quotes'] += downloader.stats['quotes_inserted']
                total_stats['errors'] += downloader.stats['errors']

                print(f"✓ Completed {trade_date}: {downloader.stats['quotes_inserted']} quotes")

            except Exception as e:
                print(f"✗ Error processing {trade_date}: {e}")
                total_stats['errors'] += 1
                continue

            # Small delay between dates
            await asyncio.sleep(0.5)

        # Print final summary
        print(f"\n{'='*60}")
        print(f"FINAL SUMMARY")
        print(f"{'='*60}")
        print(f"Dates processed:     {total_stats['dates_processed']}/{len(trading_dates)}")
        print(f"Dates skipped:       {total_stats['dates_skipped']}")
        print(f"Total contracts:     {total_stats['total_contracts']}")
        print(f"Total quotes:        {total_stats['total_quotes']:,}")
        print(f"Errors:              {total_stats['errors']}")
        print(f"{'='*60}\n")

    finally:
        await db_pool.close()


async def main():
    parser = argparse.ArgumentParser(
        description="Smart options downloader with dynamic strike ranges",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Download SPX options for December 2024
  python download_options_smart.py --ticker SPX --start 2024-12-01 --end 2024-12-31

  # Download SPY options from Dec 9 to today
  python download_options_smart.py --ticker SPY --start 2024-12-09

  # Download all SPX options from Dec 9, 2024 to present
  python download_options_smart.py --ticker SPX --start 2024-12-09 --end 2025-12-20

How it works:
  - Queries min/max price for each trading day
  - Adds buffer (SPX: ±50pts, SPY: ±5pts)
  - Downloads only strikes within that range
  - Much more efficient than fixed ranges
        """
    )

    parser.add_argument('--ticker', required=True, type=str,
                       help='Ticker symbol (SPX, SPY, etc.)')
    parser.add_argument('--start', required=True, type=str,
                       help='Start date (YYYY-MM-DD)')
    parser.add_argument('--end', type=str,
                       help='End date (YYYY-MM-DD), defaults to today')
    parser.add_argument('--db-url',
                       default='postgresql://keryx:keryx_dev@postgres:5432/keryx',
                       help='Database URL')
    parser.add_argument('--theta-url',
                       default='http://theta-terminal:25510',
                       help='ThetaData terminal URL')

    args = parser.parse_args()

    # Parse dates
    start_date = datetime.strptime(args.start, '%Y-%m-%d').date()
    end_date = datetime.strptime(args.end, '%Y-%m-%d').date() if args.end else date.today()

    await download_all_dates(
        args.ticker,
        start_date,
        end_date,
        args.db_url,
        args.theta_url
    )


if __name__ == '__main__':
    asyncio.run(main())
