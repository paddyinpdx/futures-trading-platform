#!/usr/bin/env python3
"""
Download 0DTE option chain data from ThetaData WITH GREEKS

Fetches both quotes AND greeks (delta, gamma, theta, vega, iv) for options.
Stores in option_quotes table for backtesting.

Usage:
    python download_options_with_greeks.py --ticker SPX --date 2024-12-18 --strike-min 6000 --strike-max 6100
"""

import argparse
import asyncio
import asyncpg
import requests
from datetime import datetime, date, time, timedelta
from decimal import Decimal
from typing import List, Dict, Optional
import sys
import math


def calculate_gamma_bs(
    underlying_price: float,
    strike: float,
    time_to_expiry_minutes: float,
    implied_vol: float,
    option_type: str,
    risk_free_rate: float = 0.0
) -> Optional[float]:
    """
    Calculate Gamma using Black-Scholes formula.

    For 0DTE options, we assume risk_free_rate ≈ 0.

    Gamma = N'(d1) / (S * σ * sqrt(T))

    Where:
        N'(d1) = standard normal probability density function
        S = underlying price
        σ = implied volatility (annualized)
        T = time to expiration in years

    Args:
        underlying_price: Current price of underlying
        strike: Option strike price
        time_to_expiry_minutes: Minutes until expiration
        implied_vol: Implied volatility (as decimal, e.g., 0.25 for 25%)
        option_type: 'c' for call, 'p' for put
        risk_free_rate: Annual risk-free rate (default 0 for 0DTE)

    Returns:
        Gamma value or None if calculation fails
    """
    try:
        if time_to_expiry_minutes <= 0 or implied_vol <= 0 or underlying_price <= 0:
            return None

        # Convert time to years
        T = time_to_expiry_minutes / (365 * 24 * 60)

        S = underlying_price
        K = strike
        sigma = implied_vol
        r = risk_free_rate

        # Calculate d1
        # d1 = [ln(S/K) + (r + σ²/2)T] / (σ * sqrt(T))
        sqrt_T = math.sqrt(T)
        d1 = (math.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * sqrt_T)

        # N'(d1) - standard normal PDF
        # N'(x) = (1/sqrt(2π)) * e^(-x²/2)
        n_prime_d1 = (1 / math.sqrt(2 * math.pi)) * math.exp(-0.5 * d1 ** 2)

        # Gamma = N'(d1) / (S * σ * sqrt(T))
        gamma = n_prime_d1 / (S * sigma * sqrt_T)

        # Note: Gamma is the same for calls and puts
        return gamma

    except (ValueError, ZeroDivisionError, OverflowError) as e:
        return None


class OptionsDownloaderWithGreeks:
    """Downloads 0DTE option chain data from ThetaData with Greeks"""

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
            'greeks_found': 0,
            'greeks_missing': 0,
            'gamma_calculated': 0,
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

        Returns list of quotes: [{timestamp, bid, ask, mid, ...}, ...]
        """
        # SPX uses SPXW as root for weekly options
        root = 'SPXW' if ticker == 'SPX' else ticker

        url = f"{self.theta_url}/v2/hist/option/quote"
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
                bid = Decimal(str(row[3])) / Decimal('100') if row[3] else None
                ask = Decimal(str(row[7])) / Decimal('100') if row[7] else None
                mid = (bid + ask) / 2 if bid and ask else None
                date_int = row[9]  # YYYYMMDD

                # Convert ms_of_day + date to timestamp
                date_str = str(date_int)
                day = datetime.strptime(date_str, '%Y%m%d')
                timestamp = day + timedelta(milliseconds=ms_of_day)

                quotes.append({
                    'timestamp': timestamp,
                    'strike': strike,
                    'option_type': option_type.lower(),
                    'bid': bid,
                    'ask': ask,
                    'mid': mid,
                })

            return quotes

        except requests.exceptions.RequestException as e:
            if "404" not in str(e):
                print(f"  ⚠ Error fetching quotes: {e}")
            return []

    def fetch_option_greeks(
        self,
        ticker: str,
        expiration_date: date,
        strike: int,
        option_type: str,  # 'C' or 'P'
        interval_ms: int = 60000  # 1 minute
    ) -> Dict[datetime, Dict]:
        """
        Fetch option greeks from ThetaData terminal

        Returns dict mapping timestamp -> {delta, gamma, theta, vega, iv}
        """
        # SPX uses SPXW as root for weekly options
        root = 'SPXW' if ticker == 'SPX' else ticker

        url = f"{self.theta_url}/v2/hist/option/greeks"
        params = {
            'root': root,
            'exp': expiration_date.strftime("%Y%m%d"),
            'strike': strike * 1000,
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
                return {}

            greeks_by_time = {}
            for row in data['response']:
                # ThetaData first-order Greeks format (from /v2/hist/option/greeks):
                # [ms_of_day, bid_delta, ask_delta, mid_delta,
                #  bid_gamma, ask_gamma, mid_gamma,
                #  bid_theta, ask_theta, mid_theta,
                #  bid_vega, ask_vega, mid_vega,
                #  underlying_price, date]
                # But actual response has 14 elements - using indices that work
                if len(row) < 14:
                    continue

                ms_of_day = row[0]
                # ThetaData Greeks are scaled (delta in %, gamma/theta/vega in absolute terms)
                # Use bid values (safer than mid which might not exist):
                # [1]=bid_delta, [4]=bid_gamma, [7]=bid_theta, [10]=bid_vega
                # Divide by 100 to convert delta from % to decimal
                delta = Decimal(str(row[1])) / Decimal('100') if row[1] is not None else None
                gamma = Decimal(str(row[4])) if row[4] is not None else None
                theta = Decimal(str(row[7])) if row[7] is not None else None
                vega = Decimal(str(row[10])) if row[10] is not None else None
                # IV is typically at index 9 as a decimal (0.3419 = 34.19%)
                iv = Decimal(str(row[9])) if row[9] is not None else None
                date_int = row[13]  # date is at end

                # Convert to timestamp
                date_str = str(int(date_int))
                day = datetime.strptime(date_str, '%Y%m%d')
                timestamp = day + timedelta(milliseconds=ms_of_day)

                greeks_by_time[timestamp] = {
                    'delta': delta,
                    'gamma': gamma,
                    'theta': theta,
                    'vega': vega,
                    'iv': iv
                }

            return greeks_by_time

        except requests.exceptions.RequestException as e:
            if "404" not in str(e):
                print(f"  ⚠ Error fetching greeks: {e}")
            return {}

    def format_option_symbol(self, ticker: str, expiration_date: date, strike: int, option_type: str) -> str:
        """Format option symbol (OCC format): SPXW241218C06050000"""
        exp_str = expiration_date.strftime("%y%m%d")
        strike_str = f"{strike * 1000:08d}"
        root = 'SPXW' if ticker == 'SPX' else ticker
        return f"{root}{exp_str}{option_type.upper()}{strike_str}"

    async def insert_quotes(
        self,
        ticker: str,
        expiration_date: date,
        quotes: List[Dict],
        greeks_by_time: Dict[datetime, Dict],
        underlying_prices: Dict
    ):
        """Insert option quotes with Greeks into database"""

        for quote in quotes:
            try:
                quote_ts = quote['timestamp']

                # Find nearest underlying price
                underlying_price = underlying_prices.get(quote_ts)
                if underlying_price is None:
                    closest_ts = min(underlying_prices.keys(),
                                   key=lambda ts: abs((ts - quote_ts).total_seconds()),
                                   default=None)
                    if closest_ts:
                        underlying_price = underlying_prices[closest_ts]
                    else:
                        self.stats['quotes_skipped'] += 1
                        continue

                # Get greeks for this timestamp
                greeks = greeks_by_time.get(quote_ts, {})
                if greeks:
                    self.stats['greeks_found'] += 1
                else:
                    self.stats['greeks_missing'] += 1

                # Calculate Gamma using Black-Scholes if we have IV
                # (ThetaData first-order Greeks don't include Gamma)
                gamma = None
                iv = greeks.get('iv')
                if iv and iv > 0:
                    # Calculate time to expiry in minutes
                    # For 0DTE, expiration is typically 4:00 PM ET same day
                    expiration_datetime = datetime.combine(
                        expiration_date,
                        time(16, 0)  # 4:00 PM ET market close
                    )
                    time_to_expiry_minutes = (expiration_datetime - quote_ts).total_seconds() / 60

                    if time_to_expiry_minutes > 0:
                        gamma = calculate_gamma_bs(
                            underlying_price=float(underlying_price),
                            strike=float(quote['strike']),
                            time_to_expiry_minutes=time_to_expiry_minutes,
                            implied_vol=float(iv),
                            option_type=quote['option_type'],
                            risk_free_rate=0.0  # Assume r=0 for 0DTE
                        )
                        if gamma is not None:
                            gamma = Decimal(str(gamma))
                            self.stats['gamma_calculated'] += 1

                # Format option symbol for unique constraint
                symbol = self.format_option_symbol(ticker, expiration_date, quote['strike'], quote['option_type'])

                # Insert with all fields including Greeks
                # Note: Gamma is calculated via Black-Scholes, not from ThetaData
                await self.db.execute("""
                    INSERT INTO option_quotes (
                        timestamp, symbol, option_type, strike, underlying_price,
                        bid, ask, mid,
                        delta, gamma, theta, vega, iv
                    )
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
                    ON CONFLICT (timestamp, symbol) DO UPDATE SET
                        bid = EXCLUDED.bid,
                        ask = EXCLUDED.ask,
                        mid = EXCLUDED.mid,
                        delta = EXCLUDED.delta,
                        gamma = EXCLUDED.gamma,
                        theta = EXCLUDED.theta,
                        vega = EXCLUDED.vega,
                        iv = EXCLUDED.iv,
                        underlying_price = EXCLUDED.underlying_price
                """,
                    quote_ts,
                    symbol,
                    quote['option_type'],
                    Decimal(str(quote['strike'])),
                    underlying_price,
                    quote['bid'],
                    quote['ask'],
                    quote['mid'],
                    greeks.get('delta'),
                    gamma,  # Calculated via Black-Scholes
                    greeks.get('theta'),
                    greeks.get('vega'),
                    greeks.get('iv')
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

        print(f"\nDownloading {ticker} {expiration_date} options WITH GREEKS...")
        print(f"  Strike range: {strike_min} - {strike_max} (width: {strike_width})")

        # Load underlying prices for this date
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
                print(f"  [{i}/{len(strikes)}] Strike {strike} {option_type}...", end='', flush=True)

                # Fetch quotes
                quotes = self.fetch_option_quotes(
                    ticker,
                    expiration_date,
                    strike,
                    option_type
                )

                if not quotes:
                    print(f" (no data)")
                    continue

                # Fetch greeks
                greeks_by_time = self.fetch_option_greeks(
                    ticker,
                    expiration_date,
                    strike,
                    option_type
                )

                # Insert combined data
                await self.insert_quotes(ticker, expiration_date, quotes, greeks_by_time, underlying_prices)

                greeks_pct = (len(greeks_by_time) / len(quotes) * 100) if quotes else 0
                print(f" ✓ {len(quotes)} quotes, {len(greeks_by_time)} greeks ({greeks_pct:.0f}%)")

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
        print(f"Greeks found:         {self.stats['greeks_found']}")
        print(f"Greeks missing:       {self.stats['greeks_missing']}")
        print(f"Gamma calculated:     {self.stats['gamma_calculated']} (Black-Scholes)")
        print(f"Errors:               {self.stats['errors']}")

        if self.stats['quotes_inserted'] > 0:
            greeks_coverage = (self.stats['greeks_found'] / self.stats['quotes_inserted'] * 100)
            gamma_coverage = (self.stats['gamma_calculated'] / self.stats['quotes_inserted'] * 100)
            print(f"Greeks coverage:      {greeks_coverage:.1f}%")
            print(f"Gamma coverage:       {gamma_coverage:.1f}%")

        print(f"{'='*60}\n")


async def main():
    parser = argparse.ArgumentParser(
        description="Download 0DTE option chain data from ThetaData WITH GREEKS"
    )

    parser.add_argument('--ticker', required=True, choices=['SPX', 'SPY'],
                       help='Ticker symbol')
    parser.add_argument('--date', required=True, type=str,
                       help='Expiration date (YYYY-MM-DD)')
    parser.add_argument('--strike-min', required=True, type=int,
                       help='Minimum strike')
    parser.add_argument('--strike-max', required=True, type=int,
                       help='Maximum strike')
    parser.add_argument('--db-url',
                       default='postgresql://keryx:keryx_dev@postgres:5432/keryx',
                       help='Database URL')
    parser.add_argument('--theta-url',
                       default='http://theta-terminal:25510',
                       help='ThetaData terminal URL')

    args = parser.parse_args()
    expiration_date = datetime.strptime(args.date, '%Y-%m-%d').date()

    print(f"\n{'='*60}")
    print(f"OPTIONS DATA DOWNLOAD (WITH GREEKS)")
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
        downloader = OptionsDownloaderWithGreeks(db_pool, args.theta_url)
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
