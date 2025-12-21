#!/usr/bin/env python3
"""
Download 0DTE option chain data from ThetaData

Fetches option quotes for a specific date and strike range,
stores in option_quotes table for backtesting.

Usage:
    python download_options_bulk.py --ticker SPX --date 2024-12-09 --strike-min 5800 --strike-max 6250
    python download_options_bulk.py --ticker SPY --date 2024-12-09 --strike-min 580 --strike-max 620
"""

import argparse
import asyncio
import asyncpg
import requests
from datetime import datetime, date, time, timedelta
from decimal import Decimal
from typing import List, Dict
import sys


class OptionsDownloader:
    """Downloads 0DTE option chain data from ThetaData"""

    def __init__(
        self,
        db_pool: asyncpg.Pool,
        theta_url: str = "http://localhost:25510"
    ):
        self.db = db_pool
        self.theta_url = theta_url
        self.stats = {
            'contracts_processed': 0,
            'quotes_inserted': 0,
            'quotes_skipped': 0,
            'errors': 0
        }

    def fetch_option_quotes(
        self,
        ticker: str,
        expiration_date: date,
        strike: int,
        option_type: str,  # 'C' or 'P'
        interval_ms: int = 60000  # 1 minute
    ) -> List[Dict]:
        """
        Fetch option quotes from ThetaData terminal

        Returns list of quotes: [{timestamp, bid, ask, mid, volume, ...}, ...]
        """
        # Format option symbol for ThetaData
        # SPX: SPXW241209C06000000 (expiration + C/P + strike)
        # SPY: SPY241209C00600000
        exp_str = expiration_date.strftime("%y%m%d")
        strike_str = f"{strike * 1000:08d}"  # Strike in thousandths

        if ticker == 'SPX':
            symbol = f"SPXW{exp_str}{option_type}{strike_str}"
        else:  # SPY
            symbol = f"SPY{exp_str}{option_type}{strike_str}"

        # ThetaData API endpoint
        url = f"{self.theta_url}/v2/hist/option/quote"

        # SPX uses SPXW as root for weekly options
        root = 'SPXW' if ticker == 'SPX' else ticker

        params = {
            'root': root,
            'exp': expiration_date.strftime("%Y%m%d"),
            'strike': strike * 1000,  # ThetaData expects strike in thousandths
            'right': option_type,
            'start_date': expiration_date.strftime("%Y%m%d"),
            'end_date': expiration_date.strftime("%Y%m%d"),
            'ivl': interval_ms
        }

        try:
            response = requests.get(url, params=params, timeout=30)
            response.raise_for_status()

            data = response.json()

            if 'response' not in data:
                return []

            quotes = []
            for row in data['response']:
                # ThetaData returns: [ms_of_day, bid_size, bid_exchange, bid, bid_condition,
                #                     ask_size, ask_exchange, ask, ask_condition, date]
                if len(row) < 10:
                    continue

                ms_of_day = row[0]
                bid = Decimal(str(row[3])) if row[3] else Decimal('0')
                ask = Decimal(str(row[7])) if row[7] else Decimal('0')
                mid = (bid + ask) / 2 if bid and ask else Decimal('0')
                date_int = row[9]  # YYYYMMDD

                # Convert ms_of_day + date to timestamp
                date_str = str(date_int)
                day = datetime.strptime(date_str, '%Y%m%d')
                timestamp = day + timedelta(milliseconds=ms_of_day)

                quotes.append({
                    'timestamp': timestamp,
                    'symbol': symbol,
                    'strike': strike,
                    'option_type': option_type.lower(),
                    'bid': bid,
                    'ask': ask,
                    'mid': mid,
                    'volume': 0  # Option volume not in quote endpoint
                })

            return quotes

        except requests.exceptions.RequestException as e:
            # Don't spam errors for missing contracts
            if "404" not in str(e):
                print(f"  ⚠ Error fetching {symbol}: {e}")
            return []

    async def insert_quotes(self, ticker: str, quotes: List[Dict], underlying_prices: Dict):
        """Insert option quotes into database"""

        for quote in quotes:
            try:
                # Find nearest underlying price for this timestamp
                quote_ts = quote['timestamp']
                underlying_price = underlying_prices.get(quote_ts)

                if underlying_price is None:
                    # Find closest timestamp if exact match not found
                    closest_ts = min(underlying_prices.keys(),
                                   key=lambda ts: abs((ts - quote_ts).total_seconds()),
                                   default=None)
                    if closest_ts:
                        underlying_price = underlying_prices[closest_ts]
                    else:
                        print(f"  ⚠ No underlying price for {quote_ts}, skipping quote")
                        self.stats['quotes_skipped'] += 1
                        continue

                await self.db.execute("""
                    INSERT INTO option_quotes (
                        timestamp, ticker, symbol, strike, option_type,
                        bid, ask, mid, volume, underlying_price, source
                    )
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
                    ON CONFLICT (timestamp, symbol) DO UPDATE SET
                        bid = EXCLUDED.bid,
                        ask = EXCLUDED.ask,
                        mid = EXCLUDED.mid,
                        volume = EXCLUDED.volume,
                        underlying_price = EXCLUDED.underlying_price
                """,
                    quote['timestamp'],
                    ticker,
                    quote['symbol'],
                    quote['strike'],
                    quote['option_type'],
                    quote['bid'],
                    quote['ask'],
                    quote['mid'],
                    quote['volume'],
                    underlying_price,
                    'thetadata'
                )

                self.stats['quotes_inserted'] += 1

            except Exception as e:
                print(f"✗ Error inserting quote: {e}")
                self.stats['errors'] += 1

    async def download_strike_range(
        self,
        ticker: str,
        expiration_date: date,
        strike_min: int,
        strike_max: int
    ):
        """Download all contracts for a strike range on a given date"""

        strike_width = 5 if ticker == 'SPX' else 1

        print(f"\nDownloading {ticker} {expiration_date} options...")
        print(f"  Strike range: {strike_min} - {strike_max} (width: {strike_width})")

        # Load underlying prices for this date (for underlying_price field)
        print(f"  Loading underlying prices for {expiration_date}...")
        underlying_prices = {}
        rows = await self.db.fetch("""
            SELECT timestamp, price
            FROM price_snapshots
            WHERE ticker = $1
            AND DATE(timestamp) = $2
            ORDER BY timestamp
        """, ticker, expiration_date)

        for row in rows:
            # Convert to naive datetime (remove timezone) for comparison
            ts = row['timestamp']
            if ts.tzinfo is not None:
                ts = ts.replace(tzinfo=None)
            underlying_prices[ts] = row['price']

        print(f"  Loaded {len(underlying_prices)} underlying price points")

        # Generate all strikes in range
        strikes = list(range(strike_min, strike_max + 1, strike_width))
        total_contracts = len(strikes) * 2  # Calls and Puts

        print(f"  Total contracts: {total_contracts} ({len(strikes)} strikes × 2)\n")

        for i, strike in enumerate(strikes, 1):
            # Download both call and put
            for option_type in ['C', 'P']:
                print(f"  [{i}/{len(strikes)}] Strike {strike} {option_type}...", end='')

                quotes = self.fetch_option_quotes(
                    ticker,
                    expiration_date,
                    strike,
                    option_type
                )

                if quotes:
                    await self.insert_quotes(ticker, quotes, underlying_prices)
                    print(f" ✓ {len(quotes)} quotes")
                else:
                    print(f" (no data)")

                self.stats['contracts_processed'] += 1

            # Small delay to avoid overwhelming API
            await asyncio.sleep(0.1)

    def print_stats(self):
        """Print download statistics"""
        print(f"\n{'='*60}")
        print("DOWNLOAD SUMMARY")
        print(f"{'='*60}")
        print(f"Contracts processed:  {self.stats['contracts_processed']}")
        print(f"Quotes inserted:      {self.stats['quotes_inserted']}")
        print(f"Quotes skipped:       {self.stats['quotes_skipped']}")
        print(f"Errors:               {self.stats['errors']}")
        print(f"{'='*60}\n")


async def main():
    parser = argparse.ArgumentParser(
        description="Download 0DTE option chain data from ThetaData",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Download SPX options for Dec 9, 2024
  python download_options_bulk.py \\
    --ticker SPX \\
    --date 2024-12-09 \\
    --strike-min 5800 \\
    --strike-max 6250

  # Download SPY options
  python download_options_bulk.py \\
    --ticker SPY \\
    --date 2024-12-09 \\
    --strike-min 580 \\
    --strike-max 620
        """
    )

    parser.add_argument('--ticker', required=True, choices=['SPX', 'SPY'],
                       help='Ticker symbol')
    parser.add_argument('--date', required=True, type=str,
                       help='Expiration date (YYYY-MM-DD)')
    parser.add_argument('--strike-min', required=True, type=int,
                       help='Minimum strike (e.g., 5800 for SPX, 580 for SPY)')
    parser.add_argument('--strike-max', required=True, type=int,
                       help='Maximum strike (e.g., 6250 for SPX, 625 for SPY)')
    parser.add_argument('--db-url',
                       default='postgresql://keryx:keryx_dev@postgres:5432/keryx',
                       help='Database URL')
    parser.add_argument('--theta-url',
                       default='http://theta-terminal:25510',
                       help='ThetaData terminal URL')

    args = parser.parse_args()

    # Parse date
    expiration_date = datetime.strptime(args.date, '%Y-%m-%d').date()

    print(f"\n{'='*60}")
    print(f"OPTIONS DATA DOWNLOAD")
    print(f"{'='*60}")
    print(f"Ticker:       {args.ticker}")
    print(f"Expiration:   {expiration_date}")
    print(f"Strike range: {args.strike_min} - {args.strike_max}")
    print(f"Theta URL:    {args.theta_url}")
    print(f"Database:     {args.db_url}")
    print(f"{'='*60}")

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
        downloader = OptionsDownloader(db_pool, args.theta_url)
        await downloader.download_strike_range(
            args.ticker,
            expiration_date,
            args.strike_min,
            args.strike_max
        )
        downloader.print_stats()
    finally:
        await db_pool.close()


if __name__ == '__main__':
    asyncio.run(main())
