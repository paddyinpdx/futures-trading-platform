"""
Schwab API Client for Keryx

Provides simple REST-based interface for:
- 0DTE SPX options pricing
- Order placement and management

Uses schwab-py library for all API interactions.
"""

import logging
import os
from dataclasses import dataclass
from datetime import date, datetime
from typing import Dict, List, Optional, Tuple

from schwab import auth, client
from schwab.orders.options import option_buy_to_open_market, option_sell_to_close_market

logger = logging.getLogger("SchwabClient")


@dataclass
class OptionQuote:
    """Simplified option quote for Keryx."""

    symbol: str
    strike: float
    option_type: str  # "CALL" or "PUT"

    bid: Optional[float] = None
    ask: Optional[float] = None
    last: Optional[float] = None
    mid: Optional[float] = None

    delta: Optional[float] = None
    gamma: Optional[float] = None
    theta: Optional[float] = None
    vega: Optional[float] = None
    iv: Optional[float] = None  # Implied volatility (e.g., 0.25 = 25%)

    timestamp: datetime = None

    def __post_init__(self):
        if self.timestamp is None:
            self.timestamp = datetime.now()
        if self.mid is None and self.bid is not None and self.ask is not None:
            self.mid = (self.bid + self.ask) / 2


@dataclass
class OrderResult:
    """Result from placing an order."""

    order_id: str
    status: str
    symbol: str
    filled_price: Optional[float] = None
    filled_quantity: Optional[int] = None
    message: Optional[str] = None


class SchwabClient:
    """
    REST-based Schwab API client for options trading.

    Simpler and more reliable than WebSocket streaming for 1-minute trading frequency.
    """

    def __init__(
        self,
        token_path: str = "./data/schwab_tokens.json",
        api_key: str = None,
        app_secret: str = None,
        callback_url: str = None,
        account_hash: str = None,
    ):
        """
        Initialize Schwab client.

        Args:
            token_path: Path to token JSON file
            api_key: Schwab API key (from env if not provided)
            app_secret: Schwab app secret (from env if not provided)
            callback_url: OAuth callback URL (from env if not provided)
            account_hash: Account hash for trading (explicitly provided, not from env)
        """
        self.token_path = token_path
        self.api_key = api_key or os.getenv("SCHWAB_CLIENT_ID")
        self.app_secret = app_secret or os.getenv("SCHWAB_CLIENT_SECRET")
        self.callback_url = callback_url or os.getenv(
            "SCHWAB_CALLBACK_URL", "https://localhost:8000"
        )
        self.account_hash = account_hash  # CHANGED: No longer fallback to env var

        self._client = None
        self._underlying_price_cache = {}  # Per-symbol price cache
        self._token_mtime = None  # Track token file modification time

    def reload_client(self):
        """Force reload of Schwab client (e.g., after token refresh)."""
        logger.info("🔄 Reloading Schwab client...")
        self._client = None
        self._token_mtime = None
        self._ensure_client()

    def _ensure_client(self):
        """Lazy initialization of Schwab API client with auto-reload on token change."""
        # Check if token file was modified since last load
        try:
            import os.path

            if os.path.exists(self.token_path):
                current_mtime = os.path.getmtime(self.token_path)
                if self._token_mtime and current_mtime > self._token_mtime:
                    logger.info("🔄 Token file updated, reloading client...")
                    self._client = None
                self._token_mtime = current_mtime
        except Exception as e:
            logger.warning(f"Could not check token file mtime: {e}")

        if self._client is not None:
            return

        try:
            # Try to use existing tokens
            self._client = auth.client_from_token_file(
                self.token_path, self.api_key, self.app_secret
            )
            logger.info("✅ Schwab client initialized from token file")
        except FileNotFoundError:
            logger.warning(f"Token file not found: {self.token_path}")
            logger.info("Run schwab_auth.py to generate tokens first")
            raise RuntimeError("Schwab tokens not found. Run authentication flow first.")

    # =========================================================================
    # OPTIONS PRICING
    # =========================================================================

    def get_underlying_price(self, symbol: str = "$SPX") -> Optional[float]:
        """
        Get current price of underlying (SPX, futures, etc).

        Args:
            symbol: Symbol to quote (e.g., $SPX, /MES, /MNQ)

        Returns:
            Current price as float, or None if unavailable
        """
        self._ensure_client()

        try:
            # Use get_quotes (plural) for futures symbols with /
            # This avoids URL encoding issues with the forward slash
            if "/" in symbol:
                response = self._client.get_quotes([symbol])
            else:
                response = self._client.get_quote(symbol)

            # Check response status before parsing JSON
            if response.status_code != 200:
                logger.warning(
                    f"Schwab API returned status {response.status_code} for {symbol}. "
                    "Token may be expired - re-authenticate at /schwab/login"
                )
                return self._underlying_price_cache.get(symbol)

            # Verify we got JSON response (not HTML error page)
            content_type = response.headers.get("Content-Type", "")
            if "application/json" not in content_type:
                logger.warning(
                    f"Schwab API returned non-JSON response for {symbol}. "
                    f"Content-Type: {content_type}. Token may be expired."
                )
                return self._underlying_price_cache.get(symbol)

            data = response.json()

            # Debug logging to see what we got
            logger.debug(f"Price response for {symbol}: {data}")

            # For futures symbols (e.g., /MES), Schwab returns the specific contract
            # (e.g., /MESH26). Look for keys that start with the requested symbol.
            quote = data.get(symbol, {})
            if not quote and symbol.startswith("/"):
                # Find key that starts with our symbol (e.g., /MES matches /MESH26)
                for key in data:
                    if key.startswith(symbol):
                        quote = data[key]
                        logger.debug(f"Matched futures {symbol} to {key}")
                        break

            price = quote.get("quote", {}).get("lastPrice")

            if price:
                self._underlying_price_cache[symbol] = float(price)
                return self._underlying_price_cache[symbol]

            logger.warning(f"Could not get price for {symbol}, response data: {data}")
            cached = self._underlying_price_cache.get(symbol)
            if cached:
                logger.warning(f"Using cached for {symbol}: {cached}")
                return cached
            return None

        except Exception as e:
            logger.error(f"Error fetching {symbol} price: {e}", exc_info=True)
            return self._underlying_price_cache.get(symbol)  # Returns None if no cache

    def get_underlying_open_price(self, symbol: str = "$SPX") -> float:
        """
        Get opening price of underlying (SPX) for the current day.
        This should only be called once per day and cached.

        Args:
            symbol: Symbol to quote (default $SPX)

        Returns:
            Opening price as float, or None if unavailable
        """
        self._ensure_client()

        try:
            response = self._client.get_quote(symbol)

            # Check response status before parsing JSON
            if response.status_code != 200:
                logger.warning(
                    f"Schwab API returned status {response.status_code} for {symbol} open price. "
                    "Token may be expired - re-authenticate at /schwab/login"
                )
                return None

            # Verify we got JSON response (not HTML error page)
            content_type = response.headers.get("Content-Type", "")
            if "application/json" not in content_type:
                logger.warning(
                    f"Schwab API returned non-JSON response for {symbol} open price. "
                    f"Content-Type: {content_type}. Token may be expired."
                )
                return None

            data = response.json()

            quote = data.get(symbol, {})
            open_price = quote.get("quote", {}).get("openPrice")

            if open_price:
                return float(open_price)

            logger.warning(f"Could not get opening price for {symbol}")
            return None

        except Exception as e:
            logger.error(f"Error fetching {symbol} opening price: {e}")
            return None

    def get_option_chain(
        self,
        symbol: str = "$SPX",
        contract_type: str = "ALL",
        strike_count: int = 30,
        include_underlying_quote: bool = True,
        from_date: date = None,
        to_date: date = None,
    ) -> Dict:
        """
        Get 0DTE option chain for SPX.

        Args:
            symbol: Underlying symbol (default $SPX for index)
            contract_type: "CALL", "PUT", or "ALL"
            strike_count: Number of strikes around ATM
            include_underlying_quote: Include underlying quote data
            from_date: Start date for expirations (default today)
            to_date: End date for expirations (default today)

        Returns:
            Option chain data dict
        """
        self._ensure_client()

        if from_date is None:
            from_date = date.today()
        if to_date is None:
            to_date = date.today()

        try:
            # Convert string to enum
            if isinstance(contract_type, str):
                contract_type_map = {
                    "CALL": client.Client.Options.ContractType.CALL,
                    "PUT": client.Client.Options.ContractType.PUT,
                    "ALL": client.Client.Options.ContractType.ALL,
                }
                contract_type_enum = contract_type_map.get(contract_type.upper())
                if not contract_type_enum:
                    raise ValueError(f"Invalid contract_type: {contract_type}")
            else:
                contract_type_enum = contract_type

            response = self._client.get_option_chain(
                symbol,
                contract_type=contract_type_enum,
                strike_count=strike_count,
                include_underlying_quote=include_underlying_quote,
                from_date=from_date,
                to_date=to_date,
            )

            # Check response status before parsing JSON
            if response.status_code != 200:
                logger.error(
                    f"Schwab API returned status {response.status_code} for option chain. "
                    "Token may be expired - re-authenticate at /schwab/login"
                )
                raise RuntimeError(f"Schwab API error: status {response.status_code}")

            # Verify we got JSON response (not HTML error page)
            content_type = response.headers.get("Content-Type", "")
            if "application/json" not in content_type:
                logger.error(
                    f"Schwab API returned non-JSON response for option chain. "
                    f"Content-Type: {content_type}. Token may be expired."
                )
                raise RuntimeError("Schwab API returned non-JSON response - token may be expired")

            return response.json()

        except Exception as e:
            logger.error(f"Error fetching option chain: {e}")
            raise

    def get_option_quote(self, option_symbol: str) -> Optional[OptionQuote]:
        """
        Get quote for a specific option.

        Args:
            option_symbol: Full option symbol (e.g., "SPXW  250115C06050000")

        Returns:
            OptionQuote object or None
        """
        self._ensure_client()

        try:
            response = self._client.get_quote(option_symbol)

            # Check response status before parsing JSON
            if response.status_code != 200:
                logger.warning(
                    f"Schwab API returned status {response.status_code} for {option_symbol}. "
                    "Token may be expired - re-authenticate at /schwab/login"
                )
                return None

            # Verify we got JSON response (not HTML error page)
            content_type = response.headers.get("Content-Type", "")
            if "application/json" not in content_type:
                logger.warning(
                    f"Schwab API returned non-JSON response for {option_symbol}. "
                    f"Content-Type: {content_type}. Token may be expired."
                )
                return None

            data = response.json()

            quote_data = data.get(option_symbol, {})
            if not quote_data:
                logger.warning(f"No quote data for {option_symbol}")
                return None

            quote = quote_data.get("quote", {})

            # Parse strike and type from symbol
            strike, opt_type = self._parse_option_symbol(option_symbol)

            return OptionQuote(
                symbol=option_symbol,
                strike=strike,
                option_type=opt_type,
                bid=quote.get("bidPrice"),
                ask=quote.get("askPrice"),
                last=quote.get("lastPrice"),
                delta=quote.get("delta"),
                gamma=quote.get("gamma"),
                theta=quote.get("theta"),
                vega=quote.get("vega"),
                iv=quote.get("volatility"),  # Schwab API returns this as "volatility"
            )

        except Exception as e:
            logger.error(f"Error fetching quote for {option_symbol}: {e}")
            return None

    def find_atm_strike(self, underlying_price: float = None, strike_width: int = 5) -> float:
        """
        Find the at-the-money strike for 0DTE options.

        Args:
            underlying_price: Current SPX price (fetches if not provided)
            strike_width: Strike increment (5 for SPX)

        Returns:
            ATM strike price
        """
        if underlying_price is None:
            underlying_price = self.get_underlying_price()

        # Round to nearest strike
        atm = round(underlying_price / strike_width) * strike_width
        return atm

    def get_option_by_delta(
        self,
        direction: str,
        target_delta: float = 0.50,
        underlying_price: float = None,
    ) -> Tuple[Optional[str], Optional[OptionQuote]]:
        """
        Find option symbol closest to target delta.

        Args:
            direction: "CALL" or "PUT" (or "bullish"/"bearish")
            target_delta: Target delta (default 0.50 for ATM)
            underlying_price: Current SPX price

        Returns:
            (option_symbol, OptionQuote) or (None, None)
        """
        # Normalize direction
        if direction.lower() in ("bullish", "long"):
            direction = "CALL"
        elif direction.lower() in ("bearish", "short"):
            direction = "PUT"

        direction = direction.upper()

        if underlying_price is None:
            underlying_price = self.get_underlying_price()

        try:
            chain = self.get_option_chain(
                contract_type=direction,
                strike_count=30,
                include_underlying_quote=True,
            )

            # Parse chain to find closest delta
            best_symbol = None
            best_delta_diff = float("inf")

            exp_map_key = "callExpDateMap" if direction == "CALL" else "putExpDateMap"
            exp_map = chain.get(exp_map_key, {})

            for _exp_date, strikes in exp_map.items():
                for _strike_price, contracts in strikes.items():
                    for contract in contracts:
                        delta = contract.get("delta")
                        if delta is None:
                            continue

                        delta_diff = abs(abs(delta) - target_delta)
                        if delta_diff < best_delta_diff:
                            best_delta_diff = delta_diff
                            best_symbol = contract.get("symbol")

            if best_symbol:
                quote = self.get_option_quote(best_symbol)
                return best_symbol, quote

            return None, None

        except Exception as e:
            logger.error(f"Error finding option by delta: {e}")
            return None, None

    # =========================================================================
    # ORDER EXECUTION
    # =========================================================================

    def place_option_order(
        self,
        option_symbol: str,
        direction: str,  # "BUY" or "SELL"
        quantity: int = 1,
        order_type: str = "MARKET",
    ) -> OrderResult:
        """
        Place an option order.

        Args:
            option_symbol: Full option symbol
            direction: "BUY" (open) or "SELL" (close)
            quantity: Number of contracts
            order_type: "MARKET" or "LIMIT" (only MARKET supported for now)

        Returns:
            OrderResult with order ID and status
        """
        self._ensure_client()

        if not self.account_hash:
            raise ValueError("SCHWAB_ACCOUNT_HASH not set. Cannot place orders.")

        if order_type != "MARKET":
            raise NotImplementedError("Only MARKET orders supported currently")

        try:
            # Build order using schwab-py builders
            if direction.upper() == "BUY":
                order_spec = option_buy_to_open_market(option_symbol, quantity)
            elif direction.upper() == "SELL":
                order_spec = option_sell_to_close_market(option_symbol, quantity)
            else:
                raise ValueError(f"Invalid direction: {direction}")

            # Place order
            response = self._client.place_order(self.account_hash, order_spec)

            # Extract order ID from response headers
            order_id = self._extract_order_id_from_response(response)

            logger.info(f"✅ Order placed: {direction} {quantity} {option_symbol}, ID: {order_id}")

            return OrderResult(
                order_id=order_id,
                status="PENDING",
                symbol=option_symbol,
                message="Order submitted successfully",
            )

        except Exception as e:
            logger.error(f"❌ Error placing order: {e}")
            return OrderResult(order_id="", status="FAILED", symbol=option_symbol, message=str(e))

    def get_order_status(self, order_id: str) -> OrderResult:
        """
        Get status of an order.

        Args:
            order_id: Order ID from place_order

        Returns:
            OrderResult with current status
        """
        self._ensure_client()

        if not self.account_hash:
            raise ValueError("SCHWAB_ACCOUNT_HASH not set")

        try:
            response = self._client.get_order(order_id, self.account_hash)
            order_data = response.json()

            status = order_data.get("status", "UNKNOWN")
            symbol = (
                order_data.get("orderLegCollection", [{}])[0]
                .get("instrument", {})
                .get("symbol", "")
            )

            # Extract fill info if filled
            filled_price = None
            filled_quantity = None

            if status in ("FILLED", "PARTIAL_FILL"):
                activity = order_data.get("orderActivityCollection", [])
                if activity:
                    executions = activity[0].get("executionLegs", [])
                    if executions:
                        filled_price = executions[0].get("price")
                        filled_quantity = executions[0].get("quantity")

            return OrderResult(
                order_id=order_id,
                status=status,
                symbol=symbol,
                filled_price=filled_price,
                filled_quantity=filled_quantity,
            )

        except Exception as e:
            logger.error(f"Error getting order status: {e}")
            return OrderResult(order_id=order_id, status="ERROR", symbol="", message=str(e))

    def cancel_order(self, order_id: str) -> bool:
        """
        Cancel an order.

        Args:
            order_id: Order ID to cancel

        Returns:
            True if cancelled successfully
        """
        self._ensure_client()

        if not self.account_hash:
            raise ValueError("SCHWAB_ACCOUNT_HASH not set")

        try:
            response = self._client.cancel_order(order_id, self.account_hash)

            if response.status_code == 200:
                logger.info(f"✅ Order cancelled: {order_id}")
                return True
            else:
                logger.warning(f"❌ Failed to cancel order {order_id}: {response.status_code}")
                return False

        except Exception as e:
            logger.error(f"Error cancelling order: {e}")
            return False

    def get_positions(self) -> List[Dict]:
        """
        Get current positions in account.

        Returns:
            List of position dicts
        """
        self._ensure_client()

        if not self.account_hash:
            raise ValueError("SCHWAB_ACCOUNT_HASH not set")

        try:
            response = self._client.get_account(
                self.account_hash, fields=client.Client.Account.Fields.POSITIONS
            )

            account_data = response.json()
            positions = account_data.get("securitiesAccount", {}).get("positions", [])

            return positions

        except Exception as e:
            logger.error(f"Error fetching positions: {e}")
            return []

    # =========================================================================
    # HELPERS
    # =========================================================================

    def _parse_option_symbol(self, symbol: str) -> Tuple[float, str]:
        """
        Parse option symbol to extract strike and type.

        Format: "SPXW  251231C06050000"
                 └─┬─┘  └┬┘└┘└──┬──┘
                  root  date│  strike*1000
                          type(C/P)

        Args:
            symbol: Option symbol

        Returns:
            (strike_price, option_type)
        """
        try:
            # Remove spaces and get last part
            parts = symbol.strip().split()[-1]

            # Type is the letter (C or P)
            opt_type = "CALL" if "C" in parts else "PUT"

            # Strike is last 8 digits / 1000
            strike_str = parts[-8:]
            strike = float(strike_str) / 1000

            return strike, opt_type

        except Exception as e:
            logger.error(f"Error parsing option symbol {symbol}: {e}")
            return 0.0, "CALL"

    def _extract_order_id_from_response(self, response) -> str:
        """Extract order ID from place_order response."""
        try:
            # Order ID is in Location header
            location = response.headers.get("Location", "")
            if location:
                # Format: .../accounts/{hash}/orders/{orderId}
                parts = location.split("/")
                if parts:
                    return parts[-1]

            # Fallback: generate temporary ID
            import uuid

            temp_id = str(uuid.uuid4())[:8]
            logger.warning(f"Could not extract order ID, using temporary: {temp_id}")
            return temp_id

        except Exception as e:
            logger.error(f"Error extracting order ID: {e}")
            return "unknown"
