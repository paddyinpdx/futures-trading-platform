"""
Greeks Calculator

Calculates option Greeks (IV, Gamma) using Black-Scholes model.
Used as fallback when live quotes don't include Greeks data.
"""

import math
from decimal import Decimal
from typing import Optional, Tuple

from utils.logger import log_info, log_error


def norm_cdf(x: float) -> float:
    """Standard normal cumulative distribution function."""
    return (1.0 + math.erf(x / math.sqrt(2.0))) / 2.0


def black_scholes_call(S: float, K: float, T: float, r: float, sigma: float) -> float:
    """
    Black-Scholes call option price.

    Args:
        S: Underlying price
        K: Strike price
        T: Time to expiration (in years)
        r: Risk-free rate
        sigma: Implied volatility

    Returns:
        Call option price
    """
    if T <= 0 or sigma <= 0:
        return max(S - K, 0)
    d1 = (math.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)
    return S * norm_cdf(d1) - K * math.exp(-r * T) * norm_cdf(d2)


def calculate_iv(
    option_price: float,
    S: float,
    K: float,
    T: float,
    r: float,
    option_type: str,
    max_iterations: int = 100,
    tolerance: float = 1e-6
) -> Optional[float]:
    """
    Calculate implied volatility using Newton-Raphson.

    Args:
        option_price: Current option price
        S: Underlying price
        K: Strike price
        T: Time to expiration (in years)
        r: Risk-free rate
        option_type: "call" or "put"
        max_iterations: Maximum Newton-Raphson iterations
        tolerance: Convergence tolerance

    Returns:
        Implied volatility or None if calculation fails
    """
    def objective(sigma):
        if option_type == 'call':
            return black_scholes_call(S, K, T, r, sigma) - option_price
        else:
            # Put-call parity
            return black_scholes_call(S, K, T, r, sigma) - (option_price + K * math.exp(-r * T) - S)

    def vega(sigma):
        if T <= 0 or sigma <= 0:
            return 0.0
        d1 = (math.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * math.sqrt(T))
        n_prime_d1 = (1 / math.sqrt(2 * math.pi)) * math.exp(-0.5 * d1 ** 2)
        return S * math.sqrt(T) * n_prime_d1

    sigma = 0.3  # Initial guess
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


def calculate_gamma(S: float, K: float, T: float, r: float, sigma: float) -> Optional[float]:
    """
    Calculate option gamma.

    Args:
        S: Underlying price
        K: Strike price
        T: Time to expiration (in years)
        r: Risk-free rate
        sigma: Implied volatility

    Returns:
        Gamma or None if calculation fails
    """
    if T <= 0 or sigma <= 0:
        return None
    sqrt_T = math.sqrt(T)
    d1 = (math.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * sqrt_T)
    n_prime_d1 = (1 / math.sqrt(2 * math.pi)) * math.exp(-0.5 * d1 ** 2)
    return n_prime_d1 / (S * sigma * sqrt_T)


def calculate_greeks_for_simulation(
    underlying_price: float,
    strike: float,
    option_price: float,
    option_type: str,
    minutes_to_expiry: int = 150
) -> Tuple[Optional[Decimal], Optional[Decimal]]:
    """
    Calculate IV and Gamma for simulated option quote.

    Used when live quote doesn't include Greeks data.

    Args:
        underlying_price: Current underlying price (SPX)
        strike: Option strike price
        option_price: Current option price
        option_type: "call" or "put"
        minutes_to_expiry: Minutes until expiration (default 150 for mid-day entry)

    Returns:
        Tuple of (IV as Decimal, Gamma as Decimal) or (None, None) if calculation fails
    """
    try:
        S = float(underlying_price)
        K = float(strike)
        T = minutes_to_expiry / (365 * 24 * 60)  # Convert to years
        r = 0.0  # Risk-free rate (assume 0 for simplicity)

        iv = calculate_iv(option_price, S, K, T, r, option_type)

        if iv and iv > 0 and iv <= 3.0:  # Sanity check
            gamma = calculate_gamma(S, K, T, r, iv)
            if gamma and gamma > 0:
                log_info(f"Calculated Greeks for simulation: IV={iv:.4f}, Gamma={gamma:.6f}")
                return Decimal(str(iv)), Decimal(str(gamma))

    except Exception as e:
        log_error(f"Failed to calculate Greeks for simulation: {e}")

    return None, None
