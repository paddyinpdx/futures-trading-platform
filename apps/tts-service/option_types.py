"""
Option Quote Data Types

Shared data structures for option pricing.
"""

from dataclasses import dataclass
from decimal import Decimal


@dataclass
class OptionQuote:
    """Option quote with pricing and Greeks."""
    option_type: str  # 'call' or 'put'
    strike: Decimal
    underlying_price: Decimal
    price: Decimal
    intrinsic: Decimal
    extrinsic: Decimal
    delta: Decimal
    minutes_to_expiry: int
    gamma: Decimal = Decimal("0")
    iv: Decimal = Decimal("0")  # Implied volatility
