"""
Option Pricing Service

Handles option quote retrieval from multiple sources:
- Live quotes from Schwab API
- Historical quotes from option_quotes table
- Intrinsic value calculations

Extracted from TradeManager to provide clean, testable pricing logic.
"""

from datetime import datetime, time, timedelta
from decimal import Decimal
from typing import Optional, Tuple

import asyncpg

from options.types import OptionQuote
from utils.logger import log_debug, log_error, log_warning


class OptionPricingService:
    """
    Service for retrieving option quotes from various sources.

    Supports three modes:
    1. Live: Real-time quotes from Schwab API
    2. Historical: Quotes from option_quotes database table
    3. Fallback: Intrinsic value calculation when no data available
    """

    @staticmethod
    def _normalize_option_type(option_type: str) -> str:
        """
        Normalize option_type to single-char lowercase for database queries.

        The option_quotes table stores 'c' and 'p', but callers may pass
        'call', 'put', 'CALL', 'PUT', etc.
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
        self, underlying: Decimal, strike: Decimal, option_type: str, timestamp: datetime
    ) -> OptionQuote:
        """
        Get historical option quote from option_quotes table.

        Args:
            underlying: Current SPX price
            strike: Option strike
            option_type: "call" or "put"
            timestamp: Timestamp to query (from replay)

        Returns:
            OptionQuote from historical data

        Raises:
            ValueError: If no historical data found (returns fallback quote)
        """
        time_window = timedelta(minutes=1)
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
            log_warning(
                f"No historical option data found for {option_type.upper()} {strike} "
                f"at {timestamp.isoformat()}. Using intrinsic value fallback."
            )
            return self._create_fallback_quote(underlying, strike, option_type)

        price = self._extract_price(quote_data)
        if price is None:
            log_warning(
                f"No valid price data (mid/bid/ask/last) for {option_type.upper()} "
                f"{strike} at {timestamp.isoformat()}. Using intrinsic value."
            )
            return self._create_fallback_quote(underlying, strike, option_type)

        price = Decimal(str(price))
        intrinsic = self.calc_intrinsic(underlying, strike, option_type)
        extrinsic = price - intrinsic

        log_debug(
            f"Using HISTORICAL quote: {strike} {option_type} @ ${price:.2f} "
            f"(from {quote_data['timestamp'].isoformat()})"
        )

        return OptionQuote(
            option_type=option_type,
            strike=Decimal(str(quote_data["strike"])),
            underlying_price=underlying,
            price=price,
            intrinsic=intrinsic,
            extrinsic=extrinsic,
            delta=Decimal(str(quote_data["delta"])) if quote_data["delta"] else Decimal("0"),
            gamma=Decimal(str(quote_data["gamma"])) if quote_data["gamma"] else None,
            iv=Decimal(str(quote_data["iv"])) if quote_data["iv"] else None,
            minutes_to_expiry=0,
        )

    async def get_option_quote(
        self,
        underlying: Decimal,
        strike: Decimal,
        option_type: str,
        current_time: time,
        option_symbol: str = None,
        schwab_client=None,
        simulation_timestamp: datetime = None,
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

        Returns:
            OptionQuote from live API or historical data

        Raises:
            ValueError: If no data available
        """
        # Mode 1: Simulation with historical data
        if simulation_timestamp:
            return await self.get_historical_quote(
                underlying, strike, option_type, simulation_timestamp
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
        """Get ATM quote from historical option_quotes table."""
        time_window = timedelta(minutes=1)

        quote_data = await self.db.fetchrow(
            """
            SELECT
                strike, option_type, bid, ask, mid, last,
                delta, gamma, theta, vega, iv, quote_time as timestamp
            FROM option_quotes
            WHERE quote_time >= $1
            AND quote_time <= $2
            AND option_type = $3
            AND ABS(delta - 0.5) < 0.15
            ORDER BY
                ABS(EXTRACT(EPOCH FROM (quote_time - $4))) ASC,
                ABS(delta - 0.5) ASC,
                ABS(strike - $5) ASC
            LIMIT 1
        """,
            timestamp - time_window,
            timestamp + time_window,
            self._normalize_option_type(option_type),
            timestamp,
            underlying,
        )

        if not quote_data:
            raise ValueError(
                f"No historical ATM {option_type.upper()} found near ${underlying} "
                f"at {timestamp.isoformat()}"
            )

        price = self._extract_price(quote_data)
        if price is None:
            raise ValueError(f"No valid price data for ATM {option_type.upper()}")

        price = Decimal(str(price))
        strike = Decimal(str(quote_data["strike"]))
        intrinsic = self.calc_intrinsic(underlying, strike, option_type)
        extrinsic = price - intrinsic

        log_debug(f"Using HISTORICAL ATM quote: {strike} {option_type} @ ${price:.2f}")

        return OptionQuote(
            option_type=option_type,
            strike=strike,
            underlying_price=underlying,
            price=price,
            intrinsic=intrinsic,
            extrinsic=extrinsic,
            delta=Decimal(str(quote_data["delta"])) if quote_data["delta"] else Decimal("0.50"),
            gamma=Decimal(str(quote_data["gamma"])) if quote_data["gamma"] else Decimal("0"),
            iv=Decimal(str(quote_data["iv"])) if quote_data["iv"] else Decimal("0"),
            minutes_to_expiry=0,
        )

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
                )

                return opt_quote, symbol

        except Exception as e:
            log_error(f"Live ATM quote failed: {e}")
            raise ValueError(f"Failed to get live ATM {direction} quote: {e}")

        raise ValueError(f"No live ATM quote available for {direction}")

    def _create_fallback_quote(
        self, underlying: Decimal, strike: Decimal, option_type: str
    ) -> OptionQuote:
        """Create a fallback quote using intrinsic value."""
        intrinsic = self.calc_intrinsic(underlying, strike, option_type)
        price = max(intrinsic, Decimal("0.01"))

        return OptionQuote(
            option_type=option_type,
            strike=strike,
            underlying_price=underlying,
            price=price,
            intrinsic=intrinsic,
            extrinsic=Decimal("0"),
            delta=Decimal("0"),
            gamma=None,
            iv=None,
            minutes_to_expiry=0,
        )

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
