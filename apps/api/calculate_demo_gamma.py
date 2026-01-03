#!/usr/bin/env python3
"""Calculate gamma for demo trade using Black-Scholes."""

import math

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
    """Calculate gamma."""
    if T <= 0 or sigma <= 0:
        return 0.0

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
        """Vega (derivative of option price with respect to volatility)."""
        if T <= 0 or sigma <= 0:
            return 0.0
        d1 = (math.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * math.sqrt(T))
        n_prime_d1 = (1 / math.sqrt(2 * math.pi)) * math.exp(-0.5 * d1 ** 2)
        return S * math.sqrt(T) * n_prime_d1

    # Newton-Raphson method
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

# Demo trade parameters
S = 6040.50  # Underlying price at entry
K = 6050.00  # Strike
option_price = 12.50  # Entry option price
opened_at_utc = "2024-12-18 18:30:00"  # UTC
# Convert to ET: 18:30 UTC = 13:30 ET (1:30 PM)
# Market close: 16:00 ET (4:00 PM)
# Time to expiration: 2.5 hours = 150 minutes

time_to_expiry_minutes = 150
T = time_to_expiry_minutes / (365 * 24 * 60)  # Years
r = 0.0  # Risk-free rate (assume 0 for 0DTE)

print("Demo Trade Gamma Calculation")
print("=" * 50)
print(f"Underlying (S):     ${S:.2f}")
print(f"Strike (K):         ${K:.2f}")
print(f"Option Price:       ${option_price:.2f}")
print(f"Time to Expiry:     {time_to_expiry_minutes} minutes ({T*365*24*60:.1f} min)")
print(f"Risk-free rate:     {r:.1%}")
print()

# Calculate implied volatility from option price
iv = implied_volatility(option_price, S, K, T, r, 'call')

if iv:
    print(f"Implied Volatility: {iv:.4f} ({iv*100:.2f}%)")

    # Calculate gamma
    gamma = calculate_gamma(S, K, T, r, iv)
    print(f"Gamma:              {gamma:.6f}")
    print()

    # Also calculate delta for context
    d1 = (math.log(S / K) + (r + 0.5 * iv ** 2) * T) / (iv * math.sqrt(T))
    delta = norm_cdf(d1)
    print(f"Delta:              {delta:.4f} ({delta*100:.2f}%)")

    print()
    print("SQL to update demo trade:")
    print(f"UPDATE trades SET entry_iv = {iv:.4f}, entry_gamma = {gamma:.6f} WHERE price_source = 'simulated';")
else:
    print("ERROR: Could not calculate implied volatility")
    print("The option price might be outside theoretical bounds")
