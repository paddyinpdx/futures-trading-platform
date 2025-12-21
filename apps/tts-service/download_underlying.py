#!/usr/bin/env python3
"""
Download underlying price data (SPX/SPY) from ThetaData

Fetches 1-minute OHLCV bars and stores in price_snapshots table.
This is Phase 1 of the bulk download strategy.

Usage:
    python download_underlying.py --ticker SPX --start 2024-12-09
    python download_underlying.py --ticker SPY --start 2024-12-09 --end 2024-12-31
"""

import argparse
import asyncio
import asyncpg
import requests
from datetime import datetime, date, timedelta
from decimal import Decimal
from typing import List, Dict
import sys


class UnderlyingDownloader:
    """Downloads underlying price data from ThetaData"""

    def __init__(self, db_pool: asyncpg.Pool, theta_url: str = "http://localhost:25510"):
        self.db = db_pool
        self.theta_url = theta_url
        self.stats = {
            'dates_processed': 0,
            'bars_inserted': 0,
            'bars_skipped': 0,
            'errors': 0
        }

    def fetch_ohlc_bars(
        self,
        ticker: str,
        start_date: date,
        end_date: date,
        interval_ms: int = 60000  # 1 minute
    ) -> List[Dict]:
        """
        Fetch OHLC bars from ThetaData terminal

        Returns list of bars: [{timestamp, open, high, low, close, volume}, ...]
        """
        # ThetaData expects dates in YYYYMMDD format
        start_str = start_date.strftime("%Y%m%d")
        end_str = end_date.strftime("%Y%m%d")

        # ThetaData API endpoint - use index endpoint for indices, stock for everything else
        # Common indices: SPX, VIX, NDX, RUT, DJX
        indices = ['SPX', 'VIX', 'NDX', 'RUT', 'DJX', 'SPX']
        if ticker in indices:
            url = f"{self.theta_url}/v2/hist/index/price"
        else:
            url = f"{self.theta_url}/v2/hist/stock/quote"

        params = {
            'root': ticker,
            'start_date': start_str,
            'end_date': end_str,
            'ivl': interval_ms  # Interval in milliseconds
        }

        print(f"Fetching {ticker} bars from {start_date} to {end_date}...")
        print(f"  URL: {url}")
        print(f"  Params: {params}")

        try:
            response = requests.get(url, params=params, timeout=60)
            response.raise_for_status()

            data = response.json()

            if 'response' not in data:
                print(f"⚠ Warning: Unexpected response format: {data}")
                return []

            # Check header format to determine response structure
            header_format = data.get('header', {}).get('format', [])

            bars = []
            for row in data['response']:
                if not row or len(row) == 0:
                    continue

                # Parse based on format
                if 'ms_of_day' in header_format:
                    # Both index and stock quote endpoints use ms_of_day format
                    # Index: [ms_of_day, price, date]
                    # Stock: [ms_of_day, bid_size, bid_exchange, bid, bid_condition, ask_size, ask_exchange, ask, ask_condition, date]

                    ms_of_day = row[0]

                    # Determine which format based on row length
                    if len(row) == 3:
                        # Index format
                        price = row[1]
                        date_int = row[2]
                    elif len(row) >= 10:
                        # Stock quote format: use mid-point of bid/ask
                        bid = row[3]
                        ask = row[7]
                        price = (bid + ask) / 2.0
                        date_int = row[9]
                    else:
                        continue

                    # Skip invalid prices
                    if price == 0.0:
                        continue

                    # Parse date and add milliseconds of day
                    date_str = str(date_int)
                    day = datetime.strptime(date_str, '%Y%m%d')
                    timestamp = day + timedelta(milliseconds=ms_of_day)

                    bars.append({
                        'timestamp': timestamp,
                        'open': Decimal(str(price)),
                        'high': Decimal(str(price)),
                        'low': Decimal(str(price)),
                        'close': Decimal(str(price)),
                        'volume': 0
                    })
                else:
                    # Stock endpoint format: [ms_epoch, bid, ask, mid_point, ...]
                    # or OHLC format: [ms_epoch, open, high, low, close, volume]
                    if len(row) < 5:
                        continue

                    timestamp = datetime.fromtimestamp(row[0] / 1000)

                    # Check if this is OHLC (5+ fields) or quote (bid/ask)
                    if len(row) >= 6:
                        # OHLC format
                        bars.append({
                            'timestamp': timestamp,
                            'open': Decimal(str(row[1])),
                            'high': Decimal(str(row[2])),
                            'low': Decimal(str(row[3])),
                            'close': Decimal(str(row[4])),
                            'volume': int(row[5]) if row[5] else 0
                        })
                    else:
                        # Quote format - use mid_point as price
                        mid_price = row[3] if len(row) > 3 else row[1]
                        bars.append({
                            'timestamp': timestamp,
                            'open': Decimal(str(mid_price)),
                            'high': Decimal(str(mid_price)),
                            'low': Decimal(str(mid_price)),
                            'close': Decimal(str(mid_price)),
                            'volume': 0
                        })

            print(f"✓ Fetched {len(bars)} bars")
            return bars

        except requests.exceptions.RequestException as e:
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
                    'thetadata'
                )

                self.stats['bars_inserted'] += 1

            except Exception as e:
                print(f"✗ Error inserting bar at {bar['timestamp']}: {e}")
                self.stats['errors'] += 1

    async def download_date_range(
        self,
        ticker: str,
        start_date: date,
        end_date: date
    ):
        """Download underlying data for a date range"""

        current_date = start_date

        while current_date <= end_date:
            # Download one day at a time to avoid overwhelming API
            print(f"\n--- Processing {current_date} ---")

            bars = self.fetch_ohlc_bars(ticker, current_date, current_date)

            if bars:
                await self.insert_bars(ticker, bars)
                print(f"✓ Inserted {len(bars)} bars for {current_date}")
            else:
                print(f"⚠ No data for {current_date} (weekend or holiday?)")

            self.stats['dates_processed'] += 1
            current_date += timedelta(days=1)

    def print_stats(self):
        """Print download statistics"""
        print(f"\n{'='*60}")
        print("DOWNLOAD SUMMARY")
        print(f"{'='*60}")
        print(f"Dates processed:  {self.stats['dates_processed']}")
        print(f"Bars inserted:    {self.stats['bars_inserted']}")
        print(f"Bars skipped:     {self.stats['bars_skipped']} (duplicates)")
        print(f"Errors:           {self.stats['errors']}")
        print(f"{'='*60}\n")


async def main():
    parser = argparse.ArgumentParser(
        description="Download underlying price data from ThetaData",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Download SPX from Dec 9 to today
  python download_underlying.py --ticker SPX --start 2024-12-09

  # Download SPY for specific date range
  python download_underlying.py --ticker SPY --start 2024-12-09 --end 2024-12-31

  # Use custom database URL
  python download_underlying.py --ticker SPX --start 2024-12-09 --db-url postgresql://...
        """
    )

    parser.add_argument('--ticker', required=True, type=str,
                       help='Ticker symbol (e.g., SPX, SPY, AAPL, MSFT, etc.)')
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

    print(f"\n{'='*60}")
    print(f"UNDERLYING DATA DOWNLOAD")
    print(f"{'='*60}")
    print(f"Ticker:       {args.ticker}")
    print(f"Date range:   {start_date} to {end_date}")
    print(f"Theta URL:    {args.theta_url}")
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
        downloader = UnderlyingDownloader(db_pool, args.theta_url)
        await downloader.download_date_range(args.ticker, start_date, end_date)
        downloader.print_stats()
    finally:
        await db_pool.close()


if __name__ == '__main__':
    asyncio.run(main())
