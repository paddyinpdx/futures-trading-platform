"""
Unit tests for greeks_calculator module.

Tests Black-Scholes option Greeks calculations.
"""

import pytest

# Skip if pydantic not installed (required by core modules via schemas)
pydantic = pytest.importorskip("pydantic", reason="pydantic required for greeks_calculator tests")

from decimal import Decimal

from core.greeks_calculator import (
    black_scholes_call,
    calculate_gamma,
    calculate_greeks_for_simulation,
    calculate_iv,
    norm_cdf,
)


class TestNormCdf:
    """Tests for norm_cdf function."""

    def test_cdf_at_zero(self):
        """CDF at 0 should be 0.5."""
        assert abs(norm_cdf(0) - 0.5) < 0.0001

    def test_cdf_at_negative(self):
        """CDF at large negative should approach 0."""
        assert norm_cdf(-5) < 0.01

    def test_cdf_at_positive(self):
        """CDF at large positive should approach 1."""
        assert norm_cdf(5) > 0.99


class TestBlackScholesCall:
    """Tests for black_scholes_call function."""

    def test_atm_call_price(self):
        """ATM call should have reasonable price."""
        # ATM, 1 month to expiry, 20% vol
        price = black_scholes_call(S=100, K=100, T=1 / 12, r=0, sigma=0.2)
        # Should be roughly 2-3% of underlying
        assert 1.5 < price < 4.0

    def test_deep_itm_call(self):
        """Deep ITM call should be close to intrinsic."""
        price = black_scholes_call(S=150, K=100, T=1 / 12, r=0, sigma=0.2)
        # Should be close to intrinsic (50)
        assert 48 < price < 55

    def test_deep_otm_call(self):
        """Deep OTM call should be near zero."""
        price = black_scholes_call(S=80, K=100, T=1 / 12, r=0, sigma=0.2)
        assert price < 0.5

    def test_zero_time(self):
        """At expiry, call should equal intrinsic."""
        # ITM at expiry
        price = black_scholes_call(S=110, K=100, T=0, r=0, sigma=0.2)
        assert price == 10  # Intrinsic value

        # OTM at expiry
        price = black_scholes_call(S=90, K=100, T=0, r=0, sigma=0.2)
        assert price == 0


class TestCalculateIv:
    """Tests for calculate_iv function."""

    def test_recovers_known_iv(self):
        """Should recover IV from known price."""
        # Price a call at known IV
        true_iv = 0.25
        price = black_scholes_call(S=6000, K=6000, T=1 / 365, r=0, sigma=true_iv)

        # Now try to recover IV
        recovered_iv = calculate_iv(price, S=6000, K=6000, T=1 / 365, r=0, option_type="call")

        assert recovered_iv is not None
        assert abs(recovered_iv - true_iv) < 0.01

    def test_handles_put(self):
        """Should work for put options."""
        # Price a put
        call_price = black_scholes_call(S=6000, K=6000, T=1 / 365, r=0, sigma=0.25)
        # Put-call parity: Put = Call - S + K*e^(-rT)
        put_price = call_price - 6000 + 6000

        recovered_iv = calculate_iv(put_price, S=6000, K=6000, T=1 / 365, r=0, option_type="put")

        assert recovered_iv is not None
        assert 0.1 < recovered_iv < 0.5

    def test_returns_none_for_impossible_price(self):
        """Should return None for impossible option prices."""
        # Price way too low for parameters
        result = calculate_iv(0.0001, S=6000, K=6000, T=1 / 365, r=0, option_type="call")
        # Should either return very low IV or None
        assert result is None or result < 0.01


class TestCalculateGamma:
    """Tests for calculate_gamma function."""

    def test_atm_gamma_is_highest(self):
        """ATM options should have highest gamma."""
        T = 1 / 365  # 1 day
        sigma = 0.25

        atm_gamma = calculate_gamma(S=6000, K=6000, T=T, r=0, sigma=sigma)
        itm_gamma = calculate_gamma(S=6000, K=5950, T=T, r=0, sigma=sigma)
        otm_gamma = calculate_gamma(S=6000, K=6050, T=T, r=0, sigma=sigma)

        assert atm_gamma > itm_gamma
        assert atm_gamma > otm_gamma

    def test_gamma_positive(self):
        """Gamma should always be positive."""
        gamma = calculate_gamma(S=6000, K=6000, T=1 / 365, r=0, sigma=0.25)
        assert gamma > 0

    def test_gamma_increases_near_expiry(self):
        """Gamma should increase as expiry approaches."""
        sigma = 0.25

        gamma_1day = calculate_gamma(S=6000, K=6000, T=1 / 365, r=0, sigma=sigma)
        gamma_1week = calculate_gamma(S=6000, K=6000, T=7 / 365, r=0, sigma=sigma)

        assert gamma_1day > gamma_1week

    def test_returns_none_for_zero_time(self):
        """Should return None at expiry."""
        result = calculate_gamma(S=6000, K=6000, T=0, r=0, sigma=0.25)
        assert result is None


class TestCalculateGreeksForSimulation:
    """Tests for calculate_greeks_for_simulation function."""

    def test_returns_valid_greeks_for_reasonable_inputs(self):
        """Should return valid Greeks for typical 0DTE inputs."""
        iv, gamma = calculate_greeks_for_simulation(
            underlying_price=6000,
            strike=6000,
            option_price=5.0,
            option_type="call",
            minutes_to_expiry=120,
        )

        assert iv is not None
        assert gamma is not None
        assert isinstance(iv, Decimal)
        assert isinstance(gamma, Decimal)
        assert float(iv) > 0
        assert float(gamma) > 0

    def test_returns_none_for_zero_price(self):
        """Should return None for zero option price."""
        iv, gamma = calculate_greeks_for_simulation(
            underlying_price=6000,
            strike=6000,
            option_price=0,
            option_type="call",
            minutes_to_expiry=120,
        )

        # Zero price is problematic for IV calculation
        assert iv is None or float(iv) < 0.01

    def test_works_for_puts(self):
        """Should work for put options."""
        iv, gamma = calculate_greeks_for_simulation(
            underlying_price=6000,
            strike=6000,
            option_price=5.0,
            option_type="put",
            minutes_to_expiry=120,
        )

        assert iv is not None
        assert gamma is not None
