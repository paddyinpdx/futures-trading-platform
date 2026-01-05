"""
Option Quote Data Types

Shared data structures for option pricing.
"""

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Optional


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
    gamma: Decimal | None = None  # Gamma (may be None if not available)
    iv: Decimal | None = None  # Implied volatility (may be None if not available)

    # Source metadata for transparency
    source: str = "unknown"  # "schwab", "db", "thetadata", "calculated"
    source_timestamp: Optional[datetime] = None  # When quote was captured
    greeks_source: str = "unknown"  # "live", "stored", "estimated"
    iv_source: str = "unknown"  # "market", "stored", "estimated", "default"
    fallback_chain: Optional[list] = field(default=None)  # [{source, status, reason}]
