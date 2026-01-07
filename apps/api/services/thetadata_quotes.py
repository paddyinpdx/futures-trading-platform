"""
ThetaData Quote Service

Centralized service for fetching, parsing, and storing ThetaData option quotes.
All ThetaData quote fetches should go through this service to ensure caching.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Optional

import asyncpg
import pytz

from brokers.thetadata.client import ThetaDataClient, get_theta_client
from options.types import OptionQuote
from utils.logger import log_debug, log_error, log_info


class ThetaDataQuoteService:
    """
    Centralized service for ThetaData option quotes.

    Handles:
    - Fetching quotes from ThetaData Terminal API
    - Parsing raw responses into OptionQuote objects
    - Storing quotes in option_quotes table for caching
    - Returning quotes for immediate use

    Usage:
        service = ThetaDataQuoteService(db_pool)
        quote = await service.get_quote_at_time(
            strike=6000.0,
            option_type="call",
            timestamp=datetime(2024, 12, 18, 10, 30),
            underlying_price=Decimal("6005.50")
        )
    """

    def __init__(self, db_pool: asyncpg.Pool):
        """
        Initialize the service.

        Args:
            db_pool: Database connection pool for storing quotes
        """
        self.db_pool = db_pool
        self._client: Optional[ThetaDataClient] = None

    @property
    def client(self) -> ThetaDataClient:
        """Get or create ThetaData client."""
        if self._client is None:
            self._client = get_theta_client()
        return self._client

    async def get_quote_at_time(
        self,
        strike: float,
        option_type: str,
        timestamp: datetime,
        underlying_price: Decimal,
        ticker: str = "SPX",
    ) -> Optional[OptionQuote]:
        """
        Fetch a quote from ThetaData, store it, and return it.

        This is the main entry point for getting ThetaData quotes. It:
        1. Fetches the closest quote to the target timestamp from ThetaData
        2. Parses it into an OptionQuote
        3. Stores it in the option_quotes table for future use
        4. Returns the OptionQuote for immediate use

        Args:
            strike: Option strike price
            option_type: "call" or "put"
            timestamp: Target timestamp to find quote for
            underlying_price: Current underlying price (for intrinsic calculation)
            ticker: Underlying ticker (default: SPX)

        Returns:
            OptionQuote if found, None otherwise
        """
        # Check if ThetaData is available
        if not await self.client.health_check():
            log_debug("ThetaData Terminal not available")
            return None

        # For 0DTE, expiration is the same day
        expiration = timestamp.date()
        right = "C" if option_type.lower() in ("call", "c") else "P"

        # Use SPXW for SPX weekly options
        root = "SPXW" if ticker == "SPX" else ticker

        # Fetch quote from ThetaData
        quote_data = await self.client.get_quote_at_time(
            root=root,
            expiration=expiration,
            strike=strike,
            right=right,
            target_datetime=timestamp,
        )

        if not quote_data or not quote_data.get("mid"):
            log_debug(f"No ThetaData quote found for {strike} {option_type} at {timestamp}")
            return None

        # Parse into OptionQuote
        option_quote = self._parse_quote(
            quote_data=quote_data,
            strike=Decimal(str(strike)),
            option_type=option_type,
            underlying_price=underlying_price,
            timestamp=timestamp,
            ticker=ticker,
            expiration=expiration,
        )

        # Store in database for future use
        await self._store_quote(
            quote_data=quote_data,
            strike=strike,
            option_type=option_type,
            underlying_price=underlying_price,
            timestamp=timestamp,
            ticker=ticker,
            expiration=expiration,
        )

        log_info(
            f"ThetaData quote cached: {ticker} {strike} {option_type} @ ${option_quote.price:.2f} "
            f"(fetched for {timestamp.isoformat()})"
        )

        return option_quote

    def _parse_quote(
        self,
        quote_data: dict,
        strike: Decimal,
        option_type: str,
        underlying_price: Decimal,
        timestamp: datetime,
        ticker: str,
        expiration: date,
    ) -> OptionQuote:
        """
        Parse ThetaData quote data into an OptionQuote object.

        Args:
            quote_data: Raw quote dict from ThetaData
            strike: Strike price
            option_type: "call" or "put"
            underlying_price: Current underlying price
            timestamp: Quote timestamp
            ticker: Underlying ticker
            expiration: Option expiration date

        Returns:
            OptionQuote object
        """
        price = Decimal(str(quote_data["mid"]))

        # Calculate intrinsic/extrinsic value
        intrinsic = self._calc_intrinsic(underlying_price, strike, option_type)
        extrinsic = max(price - intrinsic, Decimal("0"))

        # Calculate minutes to expiry (SPX closes at 4:00 PM ET)
        minutes_to_expiry = self._calc_minutes_to_expiry(timestamp)

        # Estimate delta (ThetaData quotes don't include Greeks)
        delta = self._estimate_delta(underlying_price, strike, option_type)

        # Estimate IV and gamma
        iv, gamma = self._estimate_greeks(
            float(underlying_price), float(strike), float(price), option_type, minutes_to_expiry
        )

        return OptionQuote(
            option_type=option_type.lower()
            if len(option_type) > 1
            else ("call" if option_type.lower() == "c" else "put"),
            strike=strike,
            underlying_price=underlying_price,
            price=price,
            intrinsic=intrinsic,
            extrinsic=extrinsic,
            delta=delta,
            gamma=Decimal(str(gamma)) if gamma else None,
            iv=Decimal(str(iv)) if iv else None,
            minutes_to_expiry=minutes_to_expiry,
            source="thetadata",
            source_timestamp=timestamp,
            greeks_source="estimated",
            iv_source="estimated",
        )

    async def _store_quote(
        self,
        quote_data: dict,
        strike: float,
        option_type: str,
        underlying_price: Decimal,
        timestamp: datetime,
        ticker: str,
        expiration: date,
    ) -> None:
        """
        Store a ThetaData quote in the option_quotes table.

        Uses ON CONFLICT to handle duplicates gracefully.

        Args:
            quote_data: Raw quote dict from ThetaData
            strike: Strike price
            option_type: "call" or "put"
            underlying_price: Current underlying price
            timestamp: Quote timestamp
            ticker: Underlying ticker
            expiration: Option expiration date
        """
        try:
            # Format option symbol (e.g., "SPXW 241218 C 6000")
            symbol = self._format_option_symbol(ticker, expiration, strike, option_type)

            # Normalize option_type to single lowercase char
            opt_type_char = option_type[0].lower() if len(option_type) > 1 else option_type.lower()

            # Extract bid/ask/mid from quote data
            bid = Decimal(str(quote_data["bid"])) if quote_data.get("bid") else None
            ask = Decimal(str(quote_data["ask"])) if quote_data.get("ask") else None
            mid = Decimal(str(quote_data["mid"])) if quote_data.get("mid") else None

            await self.db_pool.execute(
                """
                INSERT INTO option_quotes (
                    quote_time, symbol, option_type, strike, underlying_price,
                    bid, ask, mid, ticker, source
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, 'thetadata')
                ON CONFLICT (quote_time, symbol) DO UPDATE SET
                    bid = EXCLUDED.bid,
                    ask = EXCLUDED.ask,
                    mid = EXCLUDED.mid,
                    underlying_price = EXCLUDED.underlying_price
                """,
                timestamp,
                symbol,
                opt_type_char,
                Decimal(str(strike)),
                underlying_price,
                bid,
                ask,
                mid,
                ticker,
            )

        except Exception as e:
            log_error(f"Failed to store ThetaData quote: {e}")
            # Don't raise - storage failure shouldn't prevent returning the quote

    def _format_option_symbol(
        self, ticker: str, expiration: date, strike: float, option_type: str
    ) -> str:
        """
        Format option symbol for storage.

        Example: "SPXW 241218 C 6000"
        """
        root = "SPXW" if ticker == "SPX" else ticker
        exp_str = expiration.strftime("%y%m%d")
        right = "C" if option_type.lower() in ("call", "c") else "P"
        return f"{root} {exp_str} {right} {int(strike)}"

    def _calc_intrinsic(self, underlying: Decimal, strike: Decimal, option_type: str) -> Decimal:
        """Calculate intrinsic value of an option."""
        if option_type.lower() in ("call", "c"):
            return max(underlying - strike, Decimal("0"))
        else:
            return max(strike - underlying, Decimal("0"))

    def _calc_minutes_to_expiry(self, timestamp: datetime) -> int:
        """
        Calculate minutes until SPX 0DTE expiry (4:00 PM ET).

        Args:
            timestamp: Current timestamp

        Returns:
            Minutes until expiry
        """
        eastern = pytz.timezone("US/Eastern")

        if timestamp.tzinfo is None:
            timestamp = eastern.localize(timestamp)
        else:
            timestamp = timestamp.astimezone(eastern)

        # SPX 0DTE expires at 4:00 PM ET
        expiry = eastern.localize(
            datetime.combine(timestamp.date(), datetime.strptime("16:00", "%H:%M").time())
        )

        delta = expiry - timestamp
        return max(int(delta.total_seconds() / 60), 1)

    def _estimate_delta(self, underlying: Decimal, strike: Decimal, option_type: str) -> Decimal:
        """
        Estimate delta based on moneyness.

        Simple approximation - ATM options have ~0.50 delta.
        """
        moneyness = float(underlying - strike) / float(underlying)

        if option_type.lower() in ("call", "c"):
            if moneyness > 0.02:  # Deep ITM
                return Decimal("0.90")
            elif moneyness > 0:  # Slightly ITM
                return Decimal("0.60")
            elif moneyness > -0.02:  # ATM
                return Decimal("0.50")
            else:  # OTM
                return Decimal("0.30")
        else:
            if moneyness < -0.02:  # Deep ITM put
                return Decimal("-0.90")
            elif moneyness < 0:  # Slightly ITM put
                return Decimal("-0.60")
            elif moneyness < 0.02:  # ATM
                return Decimal("-0.50")
            else:  # OTM put
                return Decimal("-0.30")

    def _estimate_greeks(
        self,
        underlying: float,
        strike: float,
        price: float,
        option_type: str,
        minutes_to_expiry: int,
    ) -> tuple[Optional[float], Optional[float]]:
        """
        Estimate IV and gamma for an option.

        Uses simplified Black-Scholes inversion for IV,
        and standard gamma formula.

        Args:
            underlying: Underlying price
            strike: Strike price
            price: Option price
            option_type: "call" or "put"
            minutes_to_expiry: Minutes until expiration

        Returns:
            Tuple of (iv, gamma) or (None, None) if calculation fails
        """
        import math

        try:
            if minutes_to_expiry <= 0 or price <= 0 or underlying <= 0:
                return None, None

            # Convert time to years
            T = minutes_to_expiry / (365 * 24 * 60)

            # Simplified IV estimation using ATM approximation
            # IV ≈ price / (0.4 * underlying * sqrt(T))
            sqrt_T = math.sqrt(T)
            iv = price / (0.4 * underlying * sqrt_T)

            # Cap IV at reasonable bounds (10% to 200%)
            iv = max(0.10, min(2.0, iv))

            # Calculate gamma using Black-Scholes
            # Gamma = N'(d1) / (S * σ * sqrt(T))
            d1 = (math.log(underlying / strike) + 0.5 * iv**2 * T) / (iv * sqrt_T)
            n_prime_d1 = (1 / math.sqrt(2 * math.pi)) * math.exp(-0.5 * d1**2)
            gamma = n_prime_d1 / (underlying * iv * sqrt_T)

            return iv, gamma

        except (ValueError, ZeroDivisionError, OverflowError) as e:
            log_debug(f"Greeks estimation failed: {e}")
            return None, None


# Module-level instance for convenience
_service: Optional[ThetaDataQuoteService] = None


def get_thetadata_quote_service(db_pool: asyncpg.Pool) -> ThetaDataQuoteService:
    """
    Get or create the ThetaData quote service.

    Args:
        db_pool: Database connection pool

    Returns:
        ThetaDataQuoteService instance
    """
    global _service
    if _service is None:
        _service = ThetaDataQuoteService(db_pool)
    return _service
