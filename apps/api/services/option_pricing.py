"""
Option Pricing Service

Handles option quote retrieval from multiple sources:
- Live quotes from Schwab API
- Historical quotes from option_quotes table
- Historical quotes from ThetaData Terminal (lazy fetch)
- Black-Scholes calculations (last resort fallback)

Extracted from TradeManager to provide clean, testable pricing logic.
"""

from datetime import datetime, time, timedelta
from decimal import Decimal
from typing import Optional, Tuple

import asyncpg
import pytz

from brokers.thetadata.client import get_theta_client
from core.greeks_calculator import black_scholes_call, calculate_gamma, calculate_iv
from options.types import OptionQuote
from utils.logger import log_debug, log_error, log_info, log_warning


class OptionPricingService:
    """
    Service for retrieving option quotes from various sources.

    Supports multiple modes with fallback chain:
    1. Live: Real-time quotes from Schwab API
    2. Historical: Quotes from option_quotes database table
    3. ThetaData: Lazy fetch from ThetaData Terminal for historical quotes
    4. Black-Scholes: Calculated price with estimated IV (last resort)
    """

    # Default IV for Black-Scholes fallback
    # 0DTE ATM IV is typically 40-80% depending on time of day and market conditions
    # Using 50% as a reasonable mid-day estimate for ATM options
    DEFAULT_IV = 0.50  # 50%

    @staticmethod
    def _normalize_option_type(option_type: str) -> str:
        """
        Normalize option_type to single-char lowercase for database queries.

        The option_quotes table stores 'c' or 'p' (enforced by constraint).
        This normalizes any input format ('call', 'PUT', etc.) to 'c' or 'p'.
        """
        return option_type.lower()[0]  # 'call' -> 'c', 'PUT' -> 'p'

    def __init__(self, db_pool: asyncpg.Pool, schwab_clients: dict = None):
        """
        Initialize the pricing service.

        Args:
            db_pool: asyncpg connection pool for historical quote queries
            schwab_clients: Dict of account_name -> SchwabClient for live quotes
        """
        self.db = db_pool
        self.schwab_clients = schwab_clients or {}

    def calc_intrinsic(self, underlying: Decimal, strike: Decimal, option_type: str) -> Decimal:
        """
        Calculate intrinsic value of an option.

        Args:
            underlying: Current underlying price
            strike: Option strike price
            option_type: "call" or "put"

        Returns:
            Intrinsic value (always >= 0)
        """
        underlying = Decimal(str(underlying))
        strike = Decimal(str(strike))
        if option_type.lower() == "call":
            return max(Decimal("0"), underlying - strike)
        else:
            return max(Decimal("0"), strike - underlying)

    async def get_historical_quote(
        self,
        underlying: Decimal,
        strike: Decimal,
        option_type: str,
        timestamp: datetime,
        skip_thetadata: bool = False,
    ) -> OptionQuote:
        """
        Get historical option quote with fallback chain.

        Fallback order:
        1. option_quotes table (local DB - includes Schwab streamed data)
        2. ThetaData Terminal (historical API) - skipped if skip_thetadata=True
        3. Black-Scholes calculation (with estimated IV)

        Args:
            underlying: Current SPX price
            strike: Option strike
            option_type: "call" or "put"
            timestamp: Timestamp to query (from replay)
            skip_thetadata: If True, skip ThetaData API (use for monitoring, not entry/exit)

        Returns:
            OptionQuote from historical data or calculated fallback
        """
        fallback_chain = []

        # Step 1: Try option_quotes table
        quote = await self._query_option_quotes_table(underlying, strike, option_type, timestamp)
        if quote:
            quote.fallback_chain = [{"source": "db", "status": "success"}]
            return quote
        fallback_chain.append({"source": "db", "status": "failed", "reason": "no data"})

        # Step 2: Try ThetaData Terminal (skip during monitoring for speed)
        if not skip_thetadata:
            quote = await self._fetch_from_thetadata(
                underlying, strike, option_type, timestamp, fallback_chain
            )
            if quote:
                return quote
        else:
            fallback_chain.append(
                {"source": "thetadata", "status": "skipped", "reason": "skip_thetadata=True"}
            )

        # Step 3: Fall back to Black-Scholes calculation
        log_warning(
            f"No historical data found for {option_type.upper()} {strike} "
            f"at {timestamp.isoformat()}. Using Black-Scholes fallback."
        )
        return await self._create_black_scholes_quote(
            underlying, strike, option_type, timestamp, fallback_chain
        )

    async def _query_option_quotes_table(
        self, underlying: Decimal, strike: Decimal, option_type: str, timestamp: datetime
    ) -> Optional[OptionQuote]:
        """Query local option_quotes table for historical quote."""
        time_window = timedelta(minutes=2)  # Wider window to handle gaps in quote data
        strike_tolerance = Decimal("2.5")

        quote_data = await self.db.fetchrow(
            """
            SELECT
                strike, option_type, bid, ask, mid, last,
                delta, gamma, theta, vega, iv, quote_time as timestamp
            FROM option_quotes
            WHERE quote_time >= $1
            AND quote_time <= $2
            AND strike >= $3
            AND strike <= $4
            AND option_type = $5
            ORDER BY
                ABS(EXTRACT(EPOCH FROM (quote_time - $6))) ASC,
                ABS(strike - $7) ASC
            LIMIT 1
        """,
            timestamp - time_window,
            timestamp + time_window,
            strike - strike_tolerance,
            strike + strike_tolerance,
            self._normalize_option_type(option_type),
            timestamp,
            strike,
        )

        if not quote_data:
            return None

        price = self._extract_price(quote_data)
        if price is None:
            return None

        price = Decimal(str(price))
        intrinsic = self.calc_intrinsic(underlying, strike, option_type)
        extrinsic = price - intrinsic

        # Determine greeks/IV source based on what's available in DB
        has_greeks = quote_data["delta"] is not None
        has_iv = quote_data["iv"] is not None

        # If IV not stored, derive it from price using Newton-Raphson
        iv = None
        gamma = None
        iv_source = "unknown"

        if has_iv:
            iv = Decimal(str(quote_data["iv"]))
            iv_source = "stored"
        else:
            # Derive IV from stored price
            minutes_to_expiry = self._calc_minutes_to_expiry(timestamp)
            derived_iv, derived_gamma = self._estimate_greeks(
                float(underlying),
                float(strike),
                float(price),
                option_type,
                minutes_to_expiry,
            )
            if derived_iv:
                iv = Decimal(str(derived_iv))
                iv_source = "derived"
            if derived_gamma and not quote_data["gamma"]:
                gamma = Decimal(str(derived_gamma))

        log_debug(
            f"Using DB quote: {strike} {option_type} @ ${price:.2f} "
            f"(from {quote_data['timestamp'].isoformat()}, iv_source={iv_source})"
        )

        return OptionQuote(
            option_type=option_type,
            strike=Decimal(str(quote_data["strike"])),
            underlying_price=underlying,
            price=price,
            intrinsic=intrinsic,
            extrinsic=extrinsic,
            delta=Decimal(str(quote_data["delta"])) if quote_data["delta"] else Decimal("0"),
            gamma=Decimal(str(quote_data["gamma"])) if quote_data["gamma"] else gamma,
            iv=iv,
            minutes_to_expiry=self._calc_minutes_to_expiry(timestamp) if not has_iv else 0,
            # Source metadata
            source="db",
            source_timestamp=quote_data["timestamp"],
            greeks_source="stored" if has_greeks else "derived",
            iv_source=iv_source,
        )

    async def _fetch_from_thetadata(
        self,
        underlying: Decimal,
        strike: Decimal,
        option_type: str,
        timestamp: datetime,
        fallback_chain: list = None,
    ) -> Optional[OptionQuote]:
        """Fetch historical quote from ThetaData Terminal."""
        if fallback_chain is None:
            fallback_chain = []

        try:
            theta_client = get_theta_client()

            # Check if ThetaData Terminal is available
            if not await theta_client.health_check():
                log_debug("ThetaData Terminal not available, skipping")
                fallback_chain.append(
                    {"source": "thetadata", "status": "failed", "reason": "service unavailable"}
                )
                return None

            # For 0DTE, expiration is the same day as the timestamp
            expiration = timestamp.date()
            right = "C" if option_type.lower() == "call" else "P"

            quote_data = await theta_client.get_quote_at_time(
                root="SPXW",  # SPXW for 0DTE options (SPX only has monthly expirations)
                expiration=expiration,
                strike=float(strike),
                right=right,
                target_datetime=timestamp,
            )

            if not quote_data or not quote_data.get("mid"):
                fallback_chain.append(
                    {"source": "thetadata", "status": "failed", "reason": "no data"}
                )
                return None

            price = Decimal(str(quote_data["mid"]))
            intrinsic = self.calc_intrinsic(underlying, strike, option_type)
            extrinsic = price - intrinsic

            log_info(
                f"Using THETADATA quote: {strike} {option_type} @ ${price:.2f} "
                f"(fetched for {timestamp.isoformat()})"
            )

            # ThetaData quotes don't include greeks, estimate them
            minutes_to_expiry = self._calc_minutes_to_expiry(timestamp)
            iv, gamma = self._estimate_greeks(
                float(underlying), float(strike), float(price), option_type, minutes_to_expiry
            )

            # Build fallback chain showing success at ThetaData
            fallback_chain.append({"source": "thetadata", "status": "success"})

            return OptionQuote(
                option_type=option_type,
                strike=strike,
                underlying_price=underlying,
                price=price,
                intrinsic=intrinsic,
                extrinsic=extrinsic,
                delta=self._estimate_delta(underlying, strike, option_type),
                gamma=Decimal(str(gamma)) if gamma else None,
                iv=Decimal(str(iv)) if iv else None,
                minutes_to_expiry=minutes_to_expiry,
                # Source metadata - price from ThetaData, Greeks estimated
                source="thetadata",
                source_timestamp=timestamp,
                greeks_source="estimated",
                iv_source="estimated",
                fallback_chain=fallback_chain,
            )

        except Exception as e:
            log_error(f"ThetaData fetch failed: {e}")
            fallback_chain.append({"source": "thetadata", "status": "failed", "reason": str(e)})
            return None

    async def _create_black_scholes_quote(
        self,
        underlying: Decimal,
        strike: Decimal,
        option_type: str,
        timestamp: datetime,
        fallback_chain: list = None,
    ) -> OptionQuote:
        """
        Create a quote using Black-Scholes calculation.

        Uses estimated IV from recent option_quotes or default value.
        At expiry (settlement), returns intrinsic value only - no BS calculation.
        """
        if fallback_chain is None:
            fallback_chain = []

        # Calculate time to expiry (0DTE expires at 4pm ET / 1pm PT)
        minutes_to_expiry = self._calc_minutes_to_expiry(timestamp)

        # At expiry (settlement), option value = intrinsic only
        # No time value remains, so skip Black-Scholes entirely
        if minutes_to_expiry <= 1:
            intrinsic = self.calc_intrinsic(underlying, strike, option_type)
            price = max(intrinsic, Decimal("0.01"))  # Minimum price

            log_info(
                f"Using SETTLEMENT price: {strike} {option_type} @ ${price:.2f} "
                f"(intrinsic only, {minutes_to_expiry}min to expiry)"
            )

            fallback_chain.append({"source": "settlement", "status": "success"})

            # Delta at expiry is 1.0 for ITM, 0.0 for OTM
            is_itm = intrinsic > 0
            if option_type.lower() == "call":
                delta = Decimal("1.0") if is_itm else Decimal("0.0")
            else:
                delta = Decimal("-1.0") if is_itm else Decimal("0.0")

            return OptionQuote(
                option_type=option_type,
                strike=strike,
                underlying_price=underlying,
                price=price,
                intrinsic=intrinsic,
                extrinsic=Decimal("0"),
                delta=delta,
                gamma=Decimal("0"),  # Gamma is 0 at expiry
                iv=None,  # IV is meaningless at expiry
                minutes_to_expiry=0,
                source="settlement",
                source_timestamp=timestamp,
                greeks_source="expiry",
                iv_source="n/a",
                fallback_chain=fallback_chain,
            )

        # Try to get recent IV from database
        estimated_iv = await self._get_estimated_iv(option_type, timestamp)
        iv_source = "estimated"  # IV came from recent quotes in DB
        if not estimated_iv:
            # Use time-adjusted default IV for 0DTE
            estimated_iv = self._get_time_adjusted_iv(timestamp)
            iv_source = "default"  # Using time-adjusted default
            log_debug(f"Using time-adjusted default IV: {estimated_iv:.1%}")

        T = minutes_to_expiry / (365 * 24 * 60)  # Convert to years

        S = float(underlying)
        K = float(strike)
        r = 0.0  # Risk-free rate

        # Calculate price using Black-Scholes
        if option_type.lower() == "call":
            price = black_scholes_call(S, K, T, r, estimated_iv)
        else:
            # Put price via put-call parity
            call_price = black_scholes_call(S, K, T, r, estimated_iv)
            import math

            price = call_price - S + K * math.exp(-r * T)

        price = max(price, 0.01)  # Minimum price
        price = Decimal(str(round(price, 2)))

        intrinsic = self.calc_intrinsic(underlying, strike, option_type)
        extrinsic = max(price - intrinsic, Decimal("0"))

        # Calculate greeks
        gamma = calculate_gamma(S, K, T, r, estimated_iv)
        delta = self._estimate_delta(underlying, strike, option_type)

        log_info(
            f"Using BLACK-SCHOLES quote: {strike} {option_type} @ ${price:.2f} "
            f"(IV={estimated_iv:.1%}, {minutes_to_expiry}min to expiry)"
        )

        # Complete the fallback chain
        fallback_chain.append({"source": "calculated", "status": "success"})

        return OptionQuote(
            option_type=option_type,
            strike=strike,
            underlying_price=underlying,
            price=price,
            intrinsic=intrinsic,
            extrinsic=extrinsic,
            delta=delta,
            gamma=Decimal(str(gamma)) if gamma else None,
            iv=Decimal(str(estimated_iv)),
            minutes_to_expiry=minutes_to_expiry,
            # Source metadata - everything is calculated/estimated
            source="calculated",
            source_timestamp=timestamp,  # Use simulation timestamp, not current time
            greeks_source="estimated",
            iv_source=iv_source,
            fallback_chain=fallback_chain,
        )

    async def _get_estimated_iv(self, option_type: str, timestamp: datetime) -> Optional[float]:
        """Get estimated IV from recent option quotes in database."""
        try:
            # Look for recent ATM quotes within the last hour
            result = await self.db.fetchrow(
                """
                SELECT AVG(iv) as avg_iv
                FROM option_quotes
                WHERE option_type = $1
                AND quote_time >= $2
                AND quote_time <= $3
                AND iv IS NOT NULL
                AND iv > 0
                AND ABS(delta) BETWEEN 0.4 AND 0.6
            """,
                self._normalize_option_type(option_type),
                timestamp - timedelta(hours=1),
                timestamp + timedelta(hours=1),
            )

            if result and result["avg_iv"]:
                iv = float(result["avg_iv"])
                log_debug(f"Estimated IV from recent quotes: {iv:.1%}")
                return iv

        except Exception as e:
            log_error(f"Failed to get estimated IV: {e}")

        return None

    def _calc_minutes_to_expiry(self, timestamp: datetime) -> int:
        """Calculate minutes until 0DTE expiry (4pm ET / 1pm PT)."""
        # SPX 0DTE expires at 4pm ET = 1pm PT = 13:00 PT
        expiry_hour = 13  # 1pm PT
        expiry_minute = 0

        current_minutes = timestamp.hour * 60 + timestamp.minute
        expiry_minutes = expiry_hour * 60 + expiry_minute

        minutes_remaining = expiry_minutes - current_minutes
        return max(minutes_remaining, 1)  # At least 1 minute

    def _get_time_adjusted_iv(self, timestamp: datetime) -> float:
        """
        Get time-adjusted default IV for 0DTE options.

        Reverse-engineered from typical 0DTE ATM pricing:
        - $15 ATM at open (355 min to expiry) requires ~21% IV
        - IV decays through the day as theta accelerates
        - Small bump in power hour for gamma risk

        Returns:
            Estimated IV as a decimal (e.g., 0.21 for 21%)
        """
        hour = timestamp.hour
        minute = timestamp.minute
        time_decimal = hour + minute / 60

        # IV decays through the day (calibrated from real 0DTE data)
        # 11:42 AM real ATM IV was ~8.6%
        if time_decimal < 7.0:  # 6:30-7:00 AM - first 30 min
            return 0.21
        elif time_decimal < 8.0:  # 7:00-8:00 AM
            return 0.17
        elif time_decimal < 9.0:  # 8:00-9:00 AM
            return 0.14
        elif time_decimal < 10.0:  # 9:00-10:00 AM
            return 0.12
        elif time_decimal < 11.0:  # 10:00-11:00 AM
            return 0.10
        elif time_decimal < 12.0:  # 11:00 AM - 12:00 PM
            return 0.08
        elif time_decimal < 12.5:  # 12:00-12:30 PM
            return 0.09
        else:  # 12:30-1:00 PM - power hour gamma bump
            return 0.12

    def _estimate_delta(self, underlying: Decimal, strike: Decimal, option_type: str) -> Decimal:
        """Estimate delta based on moneyness (rough approximation)."""
        moneyness = float(underlying - strike) / float(underlying)

        if option_type.lower() == "call":
            # ATM call delta ~0.50, ITM higher, OTM lower
            if moneyness > 0.01:  # ITM
                return Decimal("0.65")
            elif moneyness < -0.01:  # OTM
                return Decimal("0.35")
            else:  # ATM
                return Decimal("0.50")
        else:
            # ATM put delta ~-0.50, ITM more negative, OTM less negative
            if moneyness < -0.01:  # ITM put
                return Decimal("-0.65")
            elif moneyness > 0.01:  # OTM put
                return Decimal("-0.35")
            else:  # ATM
                return Decimal("-0.50")

    def _estimate_greeks(
        self,
        underlying: float,
        strike: float,
        price: float,
        option_type: str,
        minutes_to_expiry: int,
    ) -> tuple:
        """Estimate IV and Gamma from price using Newton-Raphson."""
        T = minutes_to_expiry / (365 * 24 * 60)
        r = 0.0

        iv = calculate_iv(price, underlying, strike, T, r, option_type)
        gamma = None

        if iv and iv > 0:
            gamma = calculate_gamma(underlying, strike, T, r, iv)

        return iv, gamma

    async def get_option_quote(
        self,
        underlying: Decimal,
        strike: Decimal,
        option_type: str,
        current_time: time,
        option_symbol: str = None,
        schwab_client=None,
        simulation_timestamp: datetime = None,
        skip_thetadata: bool = False,
    ) -> OptionQuote:
        """
        Get option quote from Schwab API or historical data.

        Args:
            underlying: Current SPX price
            strike: Option strike
            option_type: "call" or "put"
            current_time: Current time for expiry calculation
            option_symbol: Schwab option symbol (if available)
            schwab_client: Schwab client to use for live quotes
            simulation_timestamp: Timestamp for historical simulation
            skip_thetadata: If True, skip ThetaData API (use for monitoring, not entry/exit)

        Returns:
            OptionQuote from live API or historical data

        Raises:
            ValueError: If no data available
        """
        # Mode 1: Simulation with historical data
        if simulation_timestamp:
            return await self.get_historical_quote(
                underlying, strike, option_type, simulation_timestamp, skip_thetadata
            )

        # Mode 2: Live trading with Schwab API
        if schwab_client and option_symbol:
            try:
                quote = schwab_client.get_option_quote(option_symbol)

                if quote and quote.mid:
                    log_debug(f"Using LIVE quote: {strike} {option_type} @ ${quote.mid:.2f}")

                    intrinsic = self.calc_intrinsic(underlying, strike, option_type)
                    extrinsic = Decimal(str(quote.mid)) - intrinsic

                    return OptionQuote(
                        option_type=option_type,
                        strike=strike,
                        underlying_price=underlying,
                        price=Decimal(str(quote.mid)),
                        intrinsic=intrinsic,
                        extrinsic=extrinsic,
                        delta=Decimal(str(quote.delta)) if quote.delta else Decimal("0"),
                        gamma=Decimal(str(quote.gamma)) if quote.gamma else None,
                        iv=Decimal(str(quote.iv)) if quote.iv else None,
                        minutes_to_expiry=0,
                        # Source metadata - all live from Schwab
                        source="schwab",
                        source_timestamp=datetime.now(pytz.UTC),
                        greeks_source="live",
                        iv_source="market",
                        fallback_chain=[{"source": "schwab", "status": "success"}],
                    )
            except Exception as e:
                log_error(f"Live quote failed: {e}")
                raise ValueError(
                    f"Failed to get live quote for {option_type.upper()} {strike}: {e}"
                )

        raise ValueError(
            f"No price data available for {option_type.upper()} {strike}. "
            f"Provide either simulation_timestamp (for historical) or schwab_client + option_symbol (for live)."
        )

    async def get_atm_quote(
        self,
        underlying: Decimal,
        direction: str,
        current_time: time,
        schwab_client=None,
        simulation_timestamp: datetime = None,
    ) -> Tuple[OptionQuote, Optional[str]]:
        """
        Get ATM quote from Schwab API or historical data.

        Args:
            underlying: Current underlying price
            direction: 'bullish' (call) or 'bearish' (put)
            current_time: Current time
            schwab_client: Schwab client for live quotes
            simulation_timestamp: Timestamp for historical data

        Returns:
            Tuple of (OptionQuote, option_symbol or None)

        Raises:
            ValueError: If no data available
        """
        option_type = "call" if direction == "bullish" else "put"

        # Mode 1: Historical simulation
        if simulation_timestamp:
            quote = await self._get_historical_atm_quote(
                underlying, option_type, simulation_timestamp
            )
            return quote, None

        # Mode 2: Live trading with Schwab API
        if schwab_client:
            return await self._get_live_atm_quote(underlying, direction, option_type, schwab_client)

        raise ValueError(
            f"No ATM quote available for {direction}. "
            f"Provide either simulation_timestamp or schwab_client."
        )

    async def _get_historical_atm_quote(
        self, underlying: Decimal, option_type: str, timestamp: datetime
    ) -> OptionQuote:
        """
        Get ATM quote from historical data with fallback chain.

        For ATM, we calculate strike as nearest 5-point increment to underlying.
        Then use the standard fallback chain: DB -> ThetaData -> Black-Scholes.
        """
        # Calculate ATM strike (nearest 5-point increment for SPX)
        atm_strike = Decimal(str(round(float(underlying) / 5) * 5))

        # Use the standard historical quote method with fallback chain
        return await self.get_historical_quote(underlying, atm_strike, option_type, timestamp)

    async def _get_live_atm_quote(
        self, underlying: Decimal, direction: str, option_type: str, schwab_client
    ) -> Tuple[OptionQuote, str]:
        """Get ATM quote from live Schwab API."""
        try:
            symbol, quote = schwab_client.get_option_by_delta(
                direction=direction, target_delta=0.50, underlying_price=float(underlying)
            )

            if symbol and quote and quote.mid:
                log_debug(f"Using LIVE ATM quote: {quote.strike} {direction} @ ${quote.mid:.2f}")

                strike = Decimal(str(quote.strike))
                intrinsic = self.calc_intrinsic(underlying, strike, quote.option_type.lower())
                extrinsic = Decimal(str(quote.mid)) - intrinsic

                opt_quote = OptionQuote(
                    option_type=quote.option_type.lower(),
                    strike=strike,
                    underlying_price=underlying,
                    price=Decimal(str(quote.mid)),
                    intrinsic=intrinsic,
                    extrinsic=extrinsic,
                    delta=Decimal(str(quote.delta)) if quote.delta else Decimal("0.50"),
                    gamma=Decimal(str(quote.gamma)) if quote.gamma else Decimal("0"),
                    iv=Decimal(str(quote.iv)) if quote.iv else Decimal("0"),
                    minutes_to_expiry=0,
                    # Source metadata - all live from Schwab
                    source="schwab",
                    source_timestamp=datetime.now(pytz.UTC),
                    greeks_source="live",
                    iv_source="market",
                    fallback_chain=[{"source": "schwab", "status": "success"}],
                )

                return opt_quote, symbol

        except Exception as e:
            log_error(f"Live ATM quote failed: {e}")
            raise ValueError(f"Failed to get live ATM {direction} quote: {e}")

        raise ValueError(f"No live ATM quote available for {direction}")

    def _extract_price(self, quote_data: dict) -> Optional[Decimal]:
        """Extract best available price from quote data."""
        if quote_data["mid"] is not None:
            return Decimal(str(quote_data["mid"]))
        if quote_data["bid"] and quote_data["ask"]:
            return (Decimal(str(quote_data["bid"])) + Decimal(str(quote_data["ask"]))) / 2
        if quote_data["last"]:
            return Decimal(str(quote_data["last"]))
        return None

    def is_using_live_data(self) -> bool:
        """Check if live data is available."""
        return len(self.schwab_clients) > 0
