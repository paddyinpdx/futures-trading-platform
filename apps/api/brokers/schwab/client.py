"""
Schwab API Client for Keryx

Provides simple REST-based interface for:
- Underlying price quotes (SPX, futures, etc.)
- Order placement and management (for future stock/futures trading)

Uses schwab-py library for all API interactions.
"""

import os
from dataclasses import dataclass
from typing import Any, Optional

from schwab import auth, client
from schwab.client import Client
from utils.logger import log_debug, log_error, log_warning, log_info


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
        api_key: Optional[str] = None,
        app_secret: Optional[str] = None,
        callback_url: Optional[str] = None,
        account_hash: Optional[str] = None,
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

        self._client: Optional[Client] = None
        self._underlying_price_cache: dict[str, float] = {}  # Per-symbol price cache
        self._token_mtime: Optional[float] = None  # Track token file modification time

    def reload_client(self) -> None:
        """Force reload of Schwab client (e.g., after token refresh)."""
        log_info("🔄 Reloading Schwab client...")
        self._client = None
        self._token_mtime = None
        self._ensure_client()

    def _ensure_client(self) -> None:
        """Lazy initialization of Schwab API client with auto-reload on token change."""
        # Check if token file was modified since last load
        try:
            import os.path

            if os.path.exists(self.token_path):
                current_mtime = os.path.getmtime(self.token_path)
                if self._token_mtime and current_mtime > self._token_mtime:
                    log_info("🔄 Token file updated, reloading client...")
                    self._client = None
                self._token_mtime = current_mtime
        except OSError as e:
            log_warning(f"Could not check token file mtime: {e}")

        if self._client is not None:
            return

        try:
            # Try to use existing tokens
            self._client = auth.client_from_token_file(
                self.token_path, self.api_key, self.app_secret
            )
            log_info("✅ Schwab client initialized from token file")
        except FileNotFoundError:
            log_warning(f"Token file not found: {self.token_path}")
            log_info("Run schwab_auth.py to generate tokens first")
            raise RuntimeError("Schwab tokens not found. Run authentication flow first.")

    # =========================================================================
    # PRICE QUOTES
    # =========================================================================

    def get_underlying_price(self, symbol: str) -> Optional[float]:
        """
        Get current price of underlying (SPX, futures, etc).

        Args:
            symbol: Symbol to quote (e.g., $SPX, /MES, /MNQ) - REQUIRED

        Returns:
            Current price as float, or None if unavailable
        """
        self._ensure_client()
        assert self._client is not None  # Guaranteed by _ensure_client()

        try:
            # Use get_quotes (plural) for futures symbols with /
            # This avoids URL encoding issues with the forward slash
            if "/" in symbol:
                response = self._client.get_quotes([symbol])
            else:
                response = self._client.get_quote(symbol)

            # Check response status before parsing JSON
            if response.status_code != 200:
                log_warning(
                    f"Schwab API returned status {response.status_code} for {symbol}. "
                    "Token may be expired - re-authenticate at /schwab/login"
                )
                return self._underlying_price_cache.get(symbol)

            # Verify we got JSON response (not HTML error page)
            content_type = response.headers.get("Content-Type", "")
            if "application/json" not in content_type:
                log_warning(
                    f"Schwab API returned non-JSON response for {symbol}. "
                    f"Content-Type: {content_type}. Token may be expired."
                )
                return self._underlying_price_cache.get(symbol)

            data = response.json()

            # Debug logging to see what we got
            log_debug(f"Price response for {symbol}: {data}")

            # For futures symbols (e.g., /MES), Schwab returns the specific contract
            # (e.g., /MESH26). Look for keys that start with the requested symbol.
            quote = data.get(symbol, {})
            if not quote and symbol.startswith("/"):
                # Find key that starts with our symbol (e.g., /MES matches /MESH26)
                for key in data:
                    if key.startswith(symbol):
                        quote = data[key]
                        log_debug(f"Matched futures {symbol} to {key}")
                        break

            price = quote.get("quote", {}).get("lastPrice")

            if price:
                self._underlying_price_cache[symbol] = float(price)
                return self._underlying_price_cache[symbol]

            log_warning(f"Could not get price for {symbol}, response data: {data}")
            cached = self._underlying_price_cache.get(symbol)
            if cached:
                log_warning(f"Using cached for {symbol}: {cached}")
                return cached
            return None

        except Exception as e:  # noqa: BLE001 - catch-all for external Schwab API
            # Log error but let it propagate for proper handling by caller
            log_error(f"Schwab price fetch failed for {symbol}: {e}")
            # Try cache fallback before raising
            cached = self._underlying_price_cache.get(symbol)
            if cached:
                log_warning(f"Using cached price for {symbol}: {cached}")
                return cached
            # No cache, re-raise so caller can report to ErrorService
            raise

    def get_underlying_open_price(self, symbol: str) -> Optional[float]:
        """
        Get opening price of underlying (SPX) for the current day.
        This should only be called once per day and cached.

        Args:
            symbol: Symbol to quote (e.g., $SPX, /MES, /MNQ) - REQUIRED

        Returns:
            Opening price as float, or None if unavailable
        """
        self._ensure_client()
        assert self._client is not None  # Guaranteed by _ensure_client()

        try:
            response = self._client.get_quote(symbol)

            # Check response status before parsing JSON
            if response.status_code != 200:
                log_warning(
                    f"Schwab API returned status {response.status_code} for {symbol} open price. "
                    "Token may be expired - re-authenticate at /schwab/login"
                )
                return None

            # Verify we got JSON response (not HTML error page)
            content_type = response.headers.get("Content-Type", "")
            if "application/json" not in content_type:
                log_warning(
                    f"Schwab API returned non-JSON response for {symbol} open price. "
                    f"Content-Type: {content_type}. Token may be expired."
                )
                return None

            data = response.json()

            quote = data.get(symbol, {})
            open_price = quote.get("quote", {}).get("openPrice")

            if open_price:
                return float(open_price)

            log_warning(f"Could not get opening price for {symbol}")
            return None

        except Exception as e:  # noqa: BLE001 - catch-all for external Schwab API
            log_error(f"Error fetching {symbol} opening price: {e}")
            return None

    # =========================================================================
    # ORDER MANAGEMENT (for future stock/futures trading)
    # =========================================================================

    def get_order_status(self, order_id: str) -> OrderResult:
        """
        Get status of an order.

        Args:
            order_id: Order ID from place_order

        Returns:
            OrderResult with current status
        """
        self._ensure_client()
        assert self._client is not None  # Guaranteed by _ensure_client()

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

        except Exception as e:  # noqa: BLE001 - catch-all for external Schwab API
            log_error(f"Error getting order status: {e}")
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
        assert self._client is not None  # Guaranteed by _ensure_client()

        if not self.account_hash:
            raise ValueError("SCHWAB_ACCOUNT_HASH not set")

        try:
            response = self._client.cancel_order(order_id, self.account_hash)

            if response.status_code == 200:
                log_info(f"✅ Order cancelled: {order_id}")
                return True
            else:
                log_warning(f"❌ Failed to cancel order {order_id}: {response.status_code}")
                return False

        except Exception as e:  # noqa: BLE001 - catch-all for external Schwab API
            log_error(f"Error cancelling order: {e}")
            return False

    def get_positions(self) -> list[dict[str, Any]]:  # type: ignore[explicit-any]  # External API
        """
        Get current positions in account.

        Returns:
            List of position dicts
        """
        self._ensure_client()
        assert self._client is not None  # Guaranteed by _ensure_client()

        if not self.account_hash:
            raise ValueError("SCHWAB_ACCOUNT_HASH not set")

        try:
            response = self._client.get_account(
                self.account_hash, fields=client.Client.Account.Fields.POSITIONS
            )

            account_data: dict[str, Any] = response.json()  # type: ignore[explicit-any]  # External API
            positions: list[dict[str, Any]] = account_data.get("securitiesAccount", {}).get(  # type: ignore[explicit-any]  # External API
                "positions", []
            )

            return positions

        except Exception as e:  # noqa: BLE001 - catch-all for external Schwab API
            log_error(f"Error fetching positions: {e}")
            return []

    # =========================================================================
    # HELPERS
    # =========================================================================

    def _extract_order_id_from_response(self, response: Any) -> str:  # type: ignore[explicit-any]  # External API
        """Extract order ID from place_order response."""
        try:
            # Order ID is in Location header
            location: str = response.headers.get("Location", "")
            if location:
                # Format: .../accounts/{hash}/orders/{orderId}
                parts = location.split("/")
                if parts:
                    return parts[-1]

            # Fallback: generate temporary ID
            import uuid

            temp_id = str(uuid.uuid4())[:8]
            log_warning(f"Could not extract order ID, using temporary: {temp_id}")
            return temp_id

        except (ValueError, IndexError, AttributeError) as e:
            log_error(f"Error extracting order ID: {e}")
            return "unknown"
