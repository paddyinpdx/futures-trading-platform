#!/usr/bin/env python3
"""
Download SPX/SPY underlying prices from Yahoo Finance (free alternative)

Uses yfinance library to download historical 1-minute price bars.
ThetaData requires paid subscription for historical index data, but Yahoo Finance is free.

Usage:
    python download_underlying_yahoo.py --ticker SPX --start 2024-12-09
    python download_underlying_yahoo.py --ticker SPY --start 2024-12-09 --end 2024-12-13
"""

import argparse
import asyncio
import asyncpg
import yfinance as yf
import pandas as pd
from datetime import datetime, date, timedelta
from decimal import Decimal
from typing import List, Dict
import sys


class YahooDownloader:
    """Downloads underlying prices from Yahoo Finance"""

    def __init__(self, db_pool: asyncpg.Pool):
        self.db = db_pool
        self.stats = {
            'days_processed': 0,
            'bars_inserted': 0,
            'bars_skipped': 0,
            'errors': 0
        }

    def fetch_ohlc_bars(
        self,
        ticker: str,
        start_date: date,
        end_date: date
    ) -> List[Dict]:
        """
        Fetch 1-minute OHLC bars from Yahoo Finance

        Returns list of bars: [{timestamp, open, high, low, close, volume}, ...]
        """
        # Yahoo Finance ticker symbols
        yahoo_ticker = '^SPX' if ticker == 'SPX' else ticker

        print(f"Fetching {ticker} bars from {start_date} to {end_date}...")
        print(f"  Yahoo ticker: {yahoo_ticker}")

        try:
            # Download 1-minute data
            # Note: Yahoo Finance 1min data only available for last 7 days
            # For older data, we'll use daily bars and interpolate
            data = yf.download(
                yahoo_ticker,
                start=start_date,
                end=end_date + timedelta(days=1),  # Yahoo end date is exclusive
                interval='1m',
                progress=False,
                auto_adjust=True
            )

            if data.empty:
                # Try daily data for older dates
                print(f"  1-minute data not available, trying daily bars...")
                data = yf.download(
                    yahoo_ticker,
                    start=start_date,
                    end=end_date + timedelta(days=1),
                    interval='1d',
                    progress=False,
                    auto_adjust=True
                )

                if data.empty:
                    print(f"  ⚠ No data available (weekend or holiday?)")
                    return []

            bars = []
            for timestamp, row in data.iterrows():
                # Skip rows with NaN values
                if any(pd.isna(row[col]) for col in ['Open', 'High', 'Low', 'Close']):
                    continue

                bars.append({
                    'timestamp': timestamp.to_pydatetime(),
                    'open': Decimal(str(float(row['Open']))),
                    'high': Decimal(str(float(row['High']))),
                    'low': Decimal(str(float(row['Low']))),
                    'close': Decimal(str(float(row['Close']))),
                    'volume': int(row['Volume']) if 'Volume' in row and pd.notna(row['Volume']) else 0
                })

            print(f"✓ Fetched {len(bars)} bars")
            return bars

        except Exception as e:
            print(f"✗ Error fetching data: {e}")
            self.stats['errors'] += 1
            return []

    async def insert_bars(self, ticker: str, bars: List[Dict]):
        """Insert price bars into price_snapshots table"""

        if not bars:
            return

        for bar in bars:
            try:
                # Insert into price_snapshots (using close price as primary price)
                await self.db.execute("""
                    INSERT INTO price_snapshots (timestamp, ticker, price, source)
                    VALUES ($1, $2, $3, $4)
                    ON CONFLICT (timestamp, ticker) DO NOTHING
                """,
                    bar['timestamp'],
                    ticker,
                    bar['close'],
                    'yahoo'
                )

                self.stats['bars_inserted'] += 1

            except Exception as e:
                print(f"✗ Error inserting bar: {e}")
                self.stats['errors'] += 1

    async def download_date_range(
        self,
        ticker: str,
        start_date: date,
        end_date: date
    ):
        """Download underlying prices for a date range"""

        print(f"\nDownloading {ticker} underlying prices...")
        print(f"  Date range: {start_date} to {end_date}\n")

        # Yahoo Finance works better with larger date ranges
        # Download the full range at once instead of day-by-day
        bars = self.fetch_ohlc_bars(ticker, start_date, end_date)

        if bars:
            await self.insert_bars(ticker, bars)
            print(f"✓ Inserted {len(bars)} bars into database\n")

        self.stats['days_processed'] = (end_date - start_date).days + 1

    def print_stats(self):
        """Print download statistics"""
        print(f"\n{'='*60}")
        print("DOWNLOAD SUMMARY")
        print(f"{'='*60}")
        print(f"Days processed:   {self.stats['days_processed']}")
        print(f"Bars inserted:    {self.stats['bars_inserted']}")
        print(f"Bars skipped:     {self.stats['bars_skipped']} (duplicates)")
        print(f"Errors:           {self.stats['errors']}")
        print(f"{'='*60}\n")


async def main():
    parser = argparse.ArgumentParser(
        description="Download SPX/SPY underlying prices from Yahoo Finance",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Download SPX from Dec 9, 2024 to today
  python download_underlying_yahoo.py --ticker SPX --start 2024-12-09

  # Download SPY for specific date range
  python download_underlying_yahoo.py --ticker SPY --start 2024-12-09 --end 2024-12-31

Note:
  Yahoo Finance provides:
  - 1-minute bars for last 7 days
  - Daily bars for historical data beyond 7 days
  - Free, no subscription required
        """
    )

    parser.add_argument('--ticker', required=True, choices=['SPX', 'SPY'],
                       help='Ticker symbol')
    parser.add_argument('--start', required=True, type=str,
                       help='Start date (YYYY-MM-DD)')
    parser.add_argument('--end', type=str,
                       help='End date (YYYY-MM-DD), defaults to today')
    parser.add_argument('--db-url',
                       default='postgresql://keryx:keryx_dev@postgres:5432/keryx',
                       help='Database URL')

    args = parser.parse_args()

    # Parse dates
    start_date = datetime.strptime(args.start, '%Y-%m-%d').date()
    end_date = datetime.strptime(args.end, '%Y-%m-%d').date() if args.end else date.today()

    print(f"\n{'='*60}")
    print(f"UNDERLYING DATA DOWNLOAD (Yahoo Finance)")
    print(f"{'='*60}")
    print(f"Ticker:       {args.ticker}")
    print(f"Date range:   {start_date} to {end_date}")
    print(f"Database:     {args.db_url}")
    print(f"{'='*60}\n")

    # Connect to database
    try:
        db_pool = await asyncpg.create_pool(
            args.db_url,
            min_size=1,
            max_size=5,
            command_timeout=60
        )
    except Exception as e:
        print(f"✗ Error connecting to database: {e}")
        sys.exit(1)

    try:
        downloader = YahooDownloader(db_pool)
        await downloader.download_date_range(args.ticker, start_date, end_date)
        downloader.print_stats()
    finally:
        await db_pool.close()


if __name__ == '__main__':
    asyncio.run(main())
