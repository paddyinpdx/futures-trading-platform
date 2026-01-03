#!/usr/bin/env python3
"""Lazy load IV and Gamma for simulation trades that are missing these values."""

import asyncio
import asyncpg
import math
from decimal import Decimal

def norm_cdf(x):
    """Cumulative distribution function for standard normal distribution."""
    return (1.0 + math.erf(x / math.sqrt(2.0))) / 2.0

def black_scholes_call(S, K, T, r, sigma):
    """Black-Scholes call option price."""
    if T <= 0 or sigma <= 0:
        return max(S - K, 0)
    d1 = (math.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)
    call_price = S * norm_cdf(d1) - K * math.exp(-r * T) * norm_cdf(d2)
    return call_price

def calculate_gamma(S, K, T, r, sigma):
    """Calculate gamma using Black-Scholes."""
    if T <= 0 or sigma <= 0:
        return None
    sqrt_T = math.sqrt(T)
    d1 = (math.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * sqrt_T)
    n_prime_d1 = (1 / math.sqrt(2 * math.pi)) * math.exp(-0.5 * d1 ** 2)
    gamma = n_prime_d1 / (S * sigma * sqrt_T)
    return gamma

def implied_volatility(option_price, S, K, T, r, option_type='call'):
    """Calculate implied volatility from option price using Newton-Raphson."""
    def objective(sigma):
        if option_type == 'call':
            return black_scholes_call(S, K, T, r, sigma) - option_price
        else:
            return black_scholes_call(S, K, T, r, sigma) - (option_price + K * math.exp(-r * T) - S)

    def vega(sigma):
        if T <= 0 or sigma <= 0:
            return 0.0
        d1 = (math.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * math.sqrt(T))
        n_prime_d1 = (1 / math.sqrt(2 * math.pi)) * math.exp(-0.5 * d1 ** 2)
        return S * math.sqrt(T) * n_prime_d1

    sigma = 0.3  # Initial guess
    tolerance = 1e-6
    max_iterations = 100

    for _ in range(max_iterations):
        price_diff = objective(sigma)
        if abs(price_diff) < tolerance:
            return sigma
        v = vega(sigma)
        if v == 0:
            return None
        sigma = sigma - price_diff / v
        if sigma <= 0:
            sigma = 0.01

    return sigma if abs(objective(sigma)) < 0.01 else None

async def main():
    db = await asyncpg.connect('postgresql://keryx:keryx_dev@postgres:5432/keryx')

    # Get all simulation trades missing IV or gamma
    trades = await db.fetch("""
        SELECT id, entry_price, entry_option_price, strike, option_type,
               opened_at, entry_iv, entry_gamma
        FROM trades
        WHERE price_source = 'simulated'
        AND (entry_iv IS NULL OR entry_gamma IS NULL)
        AND entry_option_price IS NOT NULL
        AND entry_price IS NOT NULL
    """)

    print(f"Found {len(trades)} simulation trades missing IV/Gamma")
    print("=" * 60)

    updated = 0
    skipped = 0

    for trade in trades:
        trade_id = trade['id']
        S = float(trade['entry_price'])
        K = float(trade['strike'])
        option_price = float(trade['entry_option_price'])
        option_type = trade['option_type']
        opened_at = trade['opened_at']

        # Assume 0DTE with 2.5 hours to expiration (typical intraday entry)
        # For more accuracy, could look up actual market close time
        time_to_expiry_minutes = 150
        T = time_to_expiry_minutes / (365 * 24 * 60)
        r = 0.0  # Risk-free rate

        try:
            # Calculate IV from option price
            iv = implied_volatility(option_price, S, K, T, r, option_type)

            if iv is None or iv <= 0 or iv > 3.0:
                print(f"⚠ Skipped {trade_id}: Invalid IV calculation (price=${option_price}, S=${S}, K=${K})")
                skipped += 1
                continue

            # Calculate gamma
            gamma = calculate_gamma(S, K, T, r, iv)

            if gamma is None or gamma < 0:
                print(f"⚠ Skipped {trade_id}: Invalid gamma (IV={iv:.4f})")
                skipped += 1
                continue

            # Update trade
            await db.execute("""
                UPDATE trades
                SET entry_iv = $1, entry_gamma = $2
                WHERE id = $3
            """, Decimal(str(iv)), Decimal(str(gamma)), trade_id)

            print(f"✓ Updated {trade_id}: IV={iv:.4f}, Gamma={gamma:.6f}")
            updated += 1

        except Exception as e:
            print(f"✗ Error processing {trade_id}: {e}")
            skipped += 1

    print()
    print("=" * 60)
    print(f"Summary: {updated} updated, {skipped} skipped")
    print("=" * 60)

    await db.close()

if __name__ == '__main__':
    asyncio.run(main())
