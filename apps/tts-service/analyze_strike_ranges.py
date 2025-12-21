#!/usr/bin/env python3
"""
Analyze underlying prices to determine optimal strike ranges for option downloads

Queries price_snapshots to find daily price ranges, then calculates
what option strike ranges to download for efficient backtesting.

Usage:
    python analyze_strike_ranges.py --ticker SPX --start 2024-12-09
    python analyze_strike_ranges.py --ticker SPY --start 2024-12-09 --buffer 25
"""

import argparse
import asyncio
import asyncpg
from datetime import datetime, date
from decimal import Decimal
from typing import Dict, List
import sys
import json


class StrikeRangeAnalyzer:
    """Analyzes underlying prices to determine option strike ranges"""

    def __init__(
        self,
        db_pool: asyncpg.Pool,
        ticker: str,
        buffer_points: int
    ):
        self.db = db_pool
        self.ticker = ticker
        self.buffer = buffer_points
        self.strike_width = 5 if ticker == 'SPX' else 1

    async def analyze_date_range(
        self,
        start_date: date,
        end_date: date
    ) -> List[Dict]:
        """
        Analyze price ranges for each trading day

        Returns: [
            {
                'date': '2024-12-09',
                'low': 6000.00,
                'high': 6050.00,
                'strike_min': 5800,  # Rounded to strike width
                'strike_max': 6250
            },
            ...
        ]
        """
        print(f"Analyzing {self.ticker} price ranges from {start_date} to {end_date}...")

        # Query daily price ranges
        rows = await self.db.fetch("""
            SELECT
                DATE(timestamp) as trading_date,
                MIN(price) as day_low,
                MAX(price) as day_high,
                COUNT(*) as bar_count
            FROM price_snapshots
            WHERE ticker = $1
              AND DATE(timestamp) >= $2
              AND DATE(timestamp) <= $3
            GROUP BY DATE(timestamp)
            ORDER BY trading_date
        """, self.ticker, start_date, end_date)

        if not rows:
            print(f"⚠ No price data found for {self.ticker} in this range")
            print(f"  Run: python download_underlying.py --ticker {self.ticker} --start {start_date}")
            return []

        print(f"✓ Found {len(rows)} trading days with data\n")

        results = []
        for row in rows:
            trading_date = row['trading_date']
            day_low = float(row['day_low'])
            day_high = float(row['day_high'])
            bar_count = row['bar_count']

            # Calculate strike range with buffer
            strike_min = self._round_strike(day_low - self.buffer, round_down=True)
            strike_max = self._round_strike(day_high + self.buffer, round_down=False)

            result = {
                'date': trading_date.strftime('%Y-%m-%d'),
                'low': day_low,
                'high': day_high,
                'bar_count': bar_count,
                'strike_min': strike_min,
                'strike_max': strike_max,
                'strike_count': int((strike_max - strike_min) / self.strike_width) + 1
            }

            results.append(result)

            # Print summary
            print(f"{result['date']}:  {day_low:>7.2f} - {day_high:>7.2f}  "
                  f"→  Strikes {strike_min:>7} - {strike_max:>7}  "
                  f"({result['strike_count']} strikes, {bar_count} bars)")

        return results

    def _round_strike(self, price: float, round_down: bool) -> int:
        """Round price to nearest valid strike"""
        if round_down:
            return int(price // self.strike_width) * self.strike_width
        else:
            return int((price // self.strike_width) + 1) * self.strike_width

    async def generate_download_plan(
        self,
        start_date: date,
        end_date: date,
        output_file: str = None
    ):
        """Generate download plan and optionally save to JSON"""

        ranges = await self.analyze_date_range(start_date, end_date)

        if not ranges:
            return

        # Calculate totals
        total_strikes = sum(r['strike_count'] for r in ranges)
        total_days = len(ranges)

        # Estimate data size (rough)
        # Each strike (C+P) × 390 minutes × ~100 bytes = ~78 KB per strike per day
        estimated_mb = (total_strikes * 0.078)

        print(f"\n{'='*60}")
        print("DOWNLOAD PLAN SUMMARY")
        print(f"{'='*60}")
        print(f"Ticker:         {self.ticker}")
        print(f"Trading days:   {total_days}")
        print(f"Total strikes:  {total_strikes:,}")
        print(f"Estimated size: ~{estimated_mb:.0f} MB")
        print(f"{'='*60}\n")

        # Generate download commands
        print("Download commands:\n")
        for r in ranges:
            print(f"python download_options_bulk.py \\")
            print(f"  --ticker {self.ticker} \\")
            print(f"  --date {r['date']} \\")
            print(f"  --strike-min {r['strike_min']} \\")
            print(f"  --strike-max {r['strike_max']}")
            print()

        # Save to JSON if requested
        if output_file:
            plan = {
                'ticker': self.ticker,
                'buffer_points': self.buffer,
                'strike_width': self.strike_width,
                'date_range': {
                    'start': start_date.strftime('%Y-%m-%d'),
                    'end': end_date.strftime('%Y-%m-%d')
                },
                'summary': {
                    'trading_days': total_days,
                    'total_strikes': total_strikes,
                    'estimated_mb': round(estimated_mb, 2)
                },
                'daily_ranges': ranges
            }

            with open(output_file, 'w') as f:
                json.dump(plan, f, indent=2)

            print(f"✓ Download plan saved to: {output_file}\n")


async def main():
    parser = argparse.ArgumentParser(
        description="Analyze price ranges to determine option strike ranges",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Analyze SPX prices and show strike ranges needed
  python analyze_strike_ranges.py --ticker SPX --start 2024-12-09

  # Analyze SPY with custom buffer
  python analyze_strike_ranges.py --ticker SPY --start 2024-12-09 --buffer 25

  # Save download plan to JSON
  python analyze_strike_ranges.py --ticker SPX --start 2024-12-09 --output plan.json
        """
    )

    parser.add_argument('--ticker', required=True, choices=['SPX', 'SPY'],
                       help='Ticker symbol')
    parser.add_argument('--start', required=True, type=str,
                       help='Start date (YYYY-MM-DD)')
    parser.add_argument('--end', type=str,
                       help='End date (YYYY-MM-DD), defaults to today')
    parser.add_argument('--buffer', type=int,
                       help='Buffer points (default: 200 for SPX, 20 for SPY)')
    parser.add_argument('--output', type=str,
                       help='Save download plan to JSON file')
    parser.add_argument('--db-url',
                       default='postgresql://keryx:keryx_dev@postgres:5432/keryx',
                       help='Database URL')

    args = parser.parse_args()

    # Parse dates
    start_date = datetime.strptime(args.start, '%Y-%m-%d').date()
    end_date = datetime.strptime(args.end, '%Y-%m-%d').date() if args.end else date.today()

    # Set default buffer based on ticker
    buffer = args.buffer if args.buffer else (200 if args.ticker == 'SPX' else 20)

    print(f"\n{'='*60}")
    print(f"STRIKE RANGE ANALYSIS")
    print(f"{'='*60}")
    print(f"Ticker:       {args.ticker}")
    print(f"Date range:   {start_date} to {end_date}")
    print(f"Buffer:       ±{buffer} points")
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
        analyzer = StrikeRangeAnalyzer(db_pool, args.ticker, buffer)
        await analyzer.generate_download_plan(start_date, end_date, args.output)
    finally:
        await db_pool.close()


if __name__ == '__main__':
    asyncio.run(main())
