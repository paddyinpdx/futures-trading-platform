"""
SPX Options Data Provider Module

A clean interface for integrating real-time SPX options data into existing applications.
Designed to replace simulated price feeds with live Schwab data.

Example usage:
    
    from spx_options_provider import SPXOptionsProvider, OptionQuote
    
    provider = SPXOptionsProvider(token_file="./tokens.json")
    
    # Callback style
    def on_quote(quote: OptionQuote):
        print(f"{quote.strike} {quote.option_type}: {quote.bid}/{quote.ask}")
    
    provider.on_quote(on_quote)
    await provider.start()
    
    # Or get current quotes dict
    quotes = provider.get_quotes()
"""

import asyncio
import datetime
import json
import logging
import time
import os
import base64
import threading
from dataclasses import dataclass, field, asdict
from typing import Optional, Callable, Dict, List, Any
from enum import Enum
import uuid
import requests
import websockets
from notify import notify

logger = logging.getLogger("SPXOptionsProvider")


# =============================================================================
# NOTIFICATION THROTTLER (Module-level singleton)
# =============================================================================

class _NotificationThrottler:
    """Module-level singleton to throttle notifications across all instances."""
    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._last_notify_time = 0
                    cls._instance._last_message = ""
                    cls._instance._same_message_cooldown = 120  # 2 minutes for same message
                    cls._instance._any_message_cooldown = 30    # 30 seconds for any message
        return cls._instance

    def notify_if_allowed(self, message: str) -> bool:
        """Only notify if cooldown passed and message is different."""
        now = time.time()
        with self._lock:
            time_since_last = now - self._last_notify_time

            # Skip if any message within short cooldown
            if time_since_last < self._any_message_cooldown:
                logger.debug(f"Notification suppressed (too soon): {message}")
                return False

            # Skip if same message within longer cooldown
            if message == self._last_message and time_since_last < self._same_message_cooldown:
                logger.debug(f"Notification suppressed (same message): {message}")
                return False

            self._last_notify_time = now
            self._last_message = message

        # notify(message)
        return True


_throttler = _NotificationThrottler()


# =============================================================================
# PUBLIC DATA CLASSES
# =============================================================================

class OptionType(Enum):
    CALL = "call"
    PUT = "put"


@dataclass
class OptionQuote:
    """
    Represents a single option quote.
    This is the main data structure your app will work with.
    """
    symbol: str
    strike: float
    option_type: OptionType

    # Price data
    bid: Optional[float] = None
    ask: Optional[float] = None
    last: Optional[float] = None
    net_change: Optional[float] = None

    # Greeks
    delta: Optional[float] = None
    gamma: Optional[float] = None
    theta: Optional[float] = None
    vega: Optional[float] = None
    iv: Optional[float] = None  # Implied volatility

    # Additional
    open_interest: Optional[int] = None
    volume: Optional[int] = None
    exp_date: Optional[str] = None

    # Metadata
    timestamp: datetime.datetime = field(default_factory=datetime.datetime.now)

    @property
    def mid(self) -> Optional[float]:
        """Calculate mid price."""
        if self.bid is not None and self.ask is not None:
            return (self.bid + self.ask) / 2
        return self.last

    @property
    def spread(self) -> Optional[float]:
        """Calculate bid-ask spread."""
        if self.bid is not None and self.ask is not None:
            return self.ask - self.bid
        return None

    def to_dict(self) -> dict:
        """Convert to dictionary for serialization."""
        d = asdict(self)
        d['option_type'] = self.option_type.value
        d['timestamp'] = self.timestamp.isoformat()
        d['mid'] = self.mid
        d['spread'] = self.spread
        return d


@dataclass
class OptionChain:
    """
    Represents the full option chain at a point in time.
    Organized by strike price for easy lookup.
    """
    underlying_price: float
    timestamp: datetime.datetime
    calls: Dict[float, OptionQuote]  # strike -> quote
    puts: Dict[float, OptionQuote]   # strike -> quote

    def get_atm_strike(self) -> float:
        """Get the at-the-money strike."""
        strikes = sorted(set(self.calls.keys()) | set(self.puts.keys()))
        if not strikes:
            return self.underlying_price
        return min(strikes, key=lambda s: abs(s - self.underlying_price))

    def get_straddle(self, strike: Optional[float] = None) -> tuple[Optional[OptionQuote], Optional[OptionQuote]]:
        """Get call and put at a strike (default: ATM)."""
        strike = strike or self.get_atm_strike()
        return self.calls.get(strike), self.puts.get(strike)


# =============================================================================
# FIELD MAPPING (Schwab API fields)
# =============================================================================

FIELD_MAP = {
    "2": "bid",
    "3": "ask",
    "4": "last",
    "8": "volume",
    "9": "open_interest",
    "10": "iv",
    "19": "net_change",
    "28": "delta",
    "29": "gamma",
    "30": "theta",
    "31": "vega",
}


# =============================================================================
# MAIN PROVIDER CLASS
# =============================================================================

class SPXOptionsProvider:
    """
    Real-time SPX options data provider using Schwab API.

    This class is designed to be a drop-in replacement for simulated
    options data in your existing application.
    """

    # Class-level lock to prevent multiple simultaneous starts
    _global_lock = threading.Lock()
    _active_instance = None

    def __init__(
        self,
        token_file: str = "/var/www/tokens/oauth_tokens.json",
        strike_range: int = 75,
        strike_width: int = 5,
        reconnect_delay: int = 5,
        market_open_hour: int = 6,
        market_close_hour: int = 13,
    ):
        """
        Initialize the options provider.

        Args:
            token_file: Path to Schwab OAuth tokens JSON file
            strike_range: How far above/below current price to track (+/- points)
            strike_width: Strike increment (5 for SPX 0DTE)
            reconnect_delay: Seconds to wait before reconnecting on error
            market_open_hour: Hour (PT) when market opens (default 6 = 6:30 AM)
            market_close_hour: Hour (PT) when market closes (default 13 = 1:00 PM)
        """
        self.token_file = token_file
        self.strike_range = strike_range
        self.strike_width = strike_width
        self.reconnect_delay = reconnect_delay
        self.market_open_hour = market_open_hour
        self.market_close_hour = market_close_hour

        # API endpoints
        self._user_pref_url = "https://api.schwabapi.com/trader/v1/userPreference"
        self._quote_url = "https://api.schwabapi.com/marketdata/v1/quotes"
        self._chain_url = "https://api.schwabapi.com/marketdata/v1/chains"

        # State
        self._quotes: Dict[str, OptionQuote] = {}
        self._underlying_price: float = 0
        self._running = False
        self._started = False
        self._ws = None
        self._credentials = None
        self._current_symbols: List[str] = []

        # Callbacks
        self._quote_callbacks: List[Callable[[OptionQuote], None]] = []
        self._chain_callbacks: List[Callable[[OptionChain], None]] = []
        self._error_callbacks: List[Callable[[Exception], None]] = []

    # =========================================================================
    # NOTIFICATION WITH COOLDOWN
    # =========================================================================

    def _notify_with_cooldown(self, message: str):
        """Only notify if cooldown has passed (uses module-level throttler)."""
        if _throttler.notify_if_allowed(message):
            logger.info(f"📢 Notified: {message}")

    # =========================================================================
    # MARKET HOURS CHECK
    # =========================================================================

    def _is_market_hours(self) -> bool:
        """Check if currently within market hours (PT timezone)."""
        import pytz
        try:
            pt = pytz.timezone("America/Los_Angeles")
            now = datetime.datetime.now(pt)

            # Weekday check (Monday=0, Sunday=6)
            if now.weekday() >= 5:  # Saturday or Sunday
                return False

            # Hour check
            if now.hour < self.market_open_hour or now.hour >= self.market_close_hour:
                return False

            return True
        except Exception:
            # If pytz not available, use simple hour check
            now = datetime.datetime.now()
            return self.market_open_hour <= now.hour < self.market_close_hour

    # =========================================================================
    # PUBLIC API - Callbacks
    # =========================================================================

    def on_quote(self, callback: Callable[[OptionQuote], None]) -> 'SPXOptionsProvider':
        """
        Register a callback for individual quote updates.
        Called every time a single option quote is updated.

        Usage:
            provider.on_quote(lambda q: print(f"{q.strike}: {q.bid}/{q.ask}"))
        """
        self._quote_callbacks.append(callback)
        return self  # Allow chaining

    def on_chain_update(self, callback: Callable[[OptionChain], None]) -> 'SPXOptionsProvider':
        """
        Register a callback for full chain updates.
        Called periodically with the complete option chain snapshot.
        """
        self._chain_callbacks.append(callback)
        return self

    def on_error(self, callback: Callable[[Exception], None]) -> 'SPXOptionsProvider':
        """Register a callback for error handling."""
        self._error_callbacks.append(callback)
        return self

    # =========================================================================
    # PUBLIC API - Data Access
    # =========================================================================

    def get_quotes(self) -> Dict[str, OptionQuote]:
        """Get all current quotes as a dict keyed by symbol."""
        return self._quotes.copy()

    def get_chain(self) -> OptionChain:
        """Get the current option chain organized by strike."""
        calls = {}
        puts = {}

        for quote in self._quotes.values():
            if quote.option_type == OptionType.CALL:
                calls[quote.strike] = quote
            else:
                puts[quote.strike] = quote

        return OptionChain(
            underlying_price=self._underlying_price,
            timestamp=datetime.datetime.now(),
            calls=calls,
            puts=puts,
        )

    def get_quote(self, strike: float, option_type: OptionType) -> Optional[OptionQuote]:
        """Get a specific option quote by strike and type."""
        for quote in self._quotes.values():
            if quote.strike == strike and quote.option_type == option_type:
                return quote
        return None

    @property
    def underlying_price(self) -> float:
        """Get the current SPX price."""
        return self._underlying_price

    @property
    def is_connected(self) -> bool:
        """Check if WebSocket is connected."""
        try:
            return self._ws is not None and self._ws.state.name == "OPEN"
        except Exception:
            return False

    # =========================================================================
    # PUBLIC API - Control
    # =========================================================================

    async def start(self):
        """
        Start the data provider. This will connect and stream indefinitely.
        Handles reconnection automatically.
        """
        # Prevent multiple simultaneous starts
        with self._global_lock:
            if SPXOptionsProvider._active_instance is not None and SPXOptionsProvider._active_instance._running:
                logger.warning("Another SPXOptionsProvider instance is already running, skipping start")
                return
            SPXOptionsProvider._active_instance = self

        if self._started:
            logger.warning("This provider instance already started, skipping")
            return

        self._started = True
        self._running = True
        logger.info("🚀 Starting SPX Options Provider")

        while self._running:
            # Don't try to stream outside market hours
            if not self._is_market_hours():
                logger.debug("Outside market hours, waiting...")
                await asyncio.sleep(60)
                continue

            try:
                await self._run_stream()
            except Exception as e:
                logger.error(f"Stream error: {e}")
                self._emit_error(e)
                self._notify_with_cooldown("Schwab streaming disconnected")

            if self._running:
                # Only log reconnect if within market hours
                if self._is_market_hours():
                    logger.info(f"🔄 Reconnecting in {self.reconnect_delay}s...")
                await asyncio.sleep(self.reconnect_delay)

    def stop(self):
        """Stop the data provider."""
        self._running = False
        with self._global_lock:
            if SPXOptionsProvider._active_instance is self:
                SPXOptionsProvider._active_instance = None
        logger.info("Stopping SPX Options Provider")

    async def start_background(self) -> asyncio.Task:
        """
        Start streaming in background task.
        Returns the task so you can await or cancel it.

        Usage:
            task = await provider.start_background()
            # ... do other stuff ...
            task.cancel()  # when done
        """
        return asyncio.create_task(self.start())

    # =========================================================================
    # INTERNAL - Schwab API
    # =========================================================================

    def _get_access_token(self) -> Optional[str]:
        """Read access token from file, refreshing if needed."""
        try:
            with open(self.token_file, 'r') as f:
                tokens = json.load(f)

            # Check if expired
            expires_at = tokens.get("expires_at")
            if expires_at:
                exp_time = datetime.datetime.fromisoformat(expires_at)
                if datetime.datetime.now() > exp_time:
                    # Try to refresh
                    if self._refresh_tokens(tokens.get("refresh_token")):
                        # Re-read the updated file
                        with open(self.token_file, 'r') as f:
                            tokens = json.load(f)

            return tokens.get("access_token")
        except Exception as e:
            logger.error(f"Failed to read token: {e}")
            return None

    def _refresh_tokens(self, refresh_token: str) -> bool:
        """Refresh the access token."""
        client_id = os.getenv("SCHWAB_CLIENT_ID")
        client_secret = os.getenv("SCHWAB_CLIENT_SECRET")

        if not client_id or not client_secret or not refresh_token:
            logger.error("Missing credentials for token refresh")
            return False

        try:
            credentials = f"{client_id}:{client_secret}"
            encoded = base64.b64encode(credentials.encode()).decode()

            response = requests.post(
                "https://api.schwabapi.com/v1/oauth/token",
                headers={
                    "Authorization": f"Basic {encoded}",
                    "Content-Type": "application/x-www-form-urlencoded"
                },
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token
                },
                timeout=10
            )

            if response.status_code != 200:
                logger.error(f"Token refresh failed: {response.status_code}")
                self._notify_with_cooldown("Schwab token refresh failed")
                return False

            tokens = response.json()

            # Add expiry metadata
            tokens["saved_at"] = datetime.datetime.now().isoformat()
            tokens["expires_at"] = (datetime.datetime.now() + datetime.timedelta(seconds=tokens.get("expires_in", 1800))).isoformat()

            # Save to file
            with open(self.token_file, 'w') as f:
                json.dump(tokens, f, indent=2)

            logger.info("🔄 Tokens refreshed automatically")
            return True

        except Exception as e:
            logger.error(f"Token refresh error: {e}")
            return False


    @property
    def _headers(self) -> dict:
        """Get auth headers."""
        token = self._get_access_token()
        return {"Authorization": f"Bearer {token}"} if token else {}

    def _get_credentials(self) -> Optional[dict]:
        """Get WebSocket streaming credentials."""
        try:
            resp = requests.get(self._user_pref_url, headers=self._headers, timeout=10)
            if resp.status_code != 200:
                logger.error(f"Credentials request failed: {resp.status_code}")
                return None

            data = resp.json()
            info = data.get("streamerInfo", [{}])[0]
            return {
                "url": info.get("streamerSocketUrl"),
                "customerId": info.get("schwabClientCustomerId"),
                "correlId": info.get("schwabClientCorrelId"),
            }
        except Exception as e:
            logger.error(f"Failed to get credentials: {e}")
            return None

    def _get_spx_price(self) -> float:
        """Fetch current SPX price."""
        for symbol in ("$SPX", "$SPX.X", "SPX"):
            try:
                resp = requests.get(
                    self._quote_url,
                    headers=self._headers,
                    params={"symbols": symbol},
                    timeout=10
                )
                if resp.status_code != 200:
                    continue

                data = resp.json()
                for key in ("$SPX", "$SPX.X", "SPX"):
                    if key in data:
                        quote = data[key].get("quote", data[key])
                        if "lastPrice" in quote:
                            price = float(quote["lastPrice"])
                            self._underlying_price = price
                            return price
            except Exception:
                continue

        logger.warning("Could not fetch SPX price, using 5900 default")
        return 5900.0

    def _get_option_symbols(self) -> List[str]:
        """Get 0DTE option symbols from chain API or generate them."""
        today = datetime.datetime.now().strftime('%Y-%m-%d')

        for symbol in ("$SPX", "$SPX.X", "SPX"):
            try:
                resp = requests.get(
                    self._chain_url,
                    headers=self._headers,
                    params={
                        "symbol": symbol,
                        "contractType": "ALL",
                        "includeQuotes": "FALSE",
                        "fromDate": today,
                        "toDate": today,
                        "strikeCount": "60",
                    },
                    timeout=15
                )

                if resp.status_code != 200:
                    continue

                chain = resp.json()
                symbols = []

                for map_name in ("callExpDateMap", "putExpDateMap"):
                    for exp_date, strikes in chain.get(map_name, {}).items():
                        if today not in exp_date.split(':')[0]:
                            continue
                        for contracts in strikes.values():
                            for contract in contracts:
                                if "symbol" in contract:
                                    symbols.append(contract["symbol"])

                if symbols:
                    logger.info(f"✅ Got {len(symbols)} symbols from chain API")
                    return symbols

            except Exception as e:
                logger.debug(f"Chain API error with {symbol}: {e}")
                continue

        # Fallback: generate symbols
        return self._generate_symbols()

    def _generate_symbols(self) -> List[str]:
        """Generate option symbols based on current price."""
        spot = round(self._get_spx_price() / self.strike_width) * self.strike_width
        today = datetime.datetime.now().strftime('%y%m%d')

        symbols = []
        for strike in range(spot - self.strike_range, spot + self.strike_range + 5, self.strike_width):
            strike_fmt = f"{strike * 1000:08d}"
            symbols.append(f"SPXW  {today}C{strike_fmt}")
            symbols.append(f"SPXW  {today}P{strike_fmt}")

        logger.info(f"Generated {len(symbols)} symbols")
        return symbols

    # =========================================================================
    # INTERNAL - Streaming
    # =========================================================================

    async def _run_stream(self):
        """Main streaming loop."""
        self._credentials = self._get_credentials()
        if not self._credentials:
            raise RuntimeError("Failed to get streaming credentials")

        self._underlying_price = self._get_spx_price()
        self._current_symbols = self._get_option_symbols()

        if not self._current_symbols:
            raise RuntimeError("No symbols to subscribe to")

        async with websockets.connect(self._credentials['url']) as ws:
            self._ws = ws

            if not await self._login():
                raise RuntimeError("Login failed")

            await self._subscribe(self._current_symbols)

            tasks = [
                asyncio.create_task(self._receive_loop()),
                asyncio.create_task(self._keepalive_loop()),
                asyncio.create_task(self._price_monitor_loop()),
            ]

            try:
                await asyncio.gather(*tasks)
            finally:
                for t in tasks:
                    t.cancel()

    async def _login(self) -> bool:
        """Send login request."""
        msg = {
            "requests": [{
                "service": "ADMIN",
                "requestid": str(uuid.uuid4()),
                "command": "LOGIN",
                "SchwabClientCustomerId": self._credentials["customerId"],
                "SchwabClientCorrelId": self._credentials["correlId"],
                "parameters": {
                    "Authorization": self._get_access_token(),
                    "SchwabClientChannel": "N9",
                    "SchwabClientFunctionId": "APIAPP"
                }
            }]
        }

        await self._ws.send(json.dumps(msg))
        resp = json.loads(await self._ws.recv())

        code = resp.get("response", [{}])[0].get("content", {}).get("code")
        if code == 0:
            logger.info("✅ Login successful")
            self._notify_with_cooldown("Schwab options streaming connected")
            return True
        
        logger.error(f"❌ Login failed: {resp}")
        return False
    
    async def _subscribe(self, symbols: List[str], command: str = "SUBS"):
        """Subscribe to symbols."""
        msg = {
            "requests": [{
                "service": "LEVELONE_OPTIONS",
                "requestid": str(uuid.uuid4()),
                "command": command,
                "SchwabClientCustomerId": self._credentials["customerId"],
                "SchwabClientCorrelId": self._credentials["correlId"],
                "parameters": {
                    "keys": ",".join(symbols),
                    "fields": "0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23,24,25,26,27,28,29,30,31"
                }
            }]
        }
        await self._ws.send(json.dumps(msg))
        logger.info(f"📊 Subscribed to {len(symbols)} symbols")
    
    async def _receive_loop(self):
        """Receive and process messages."""
        async for message in self._ws:
            try:
                data = json.loads(message)
                if "data" in data:
                    self._process_data(data)
            except Exception as e:
                logger.error(f"Message error: {e}")
    
    def _process_data(self, data: dict):
        """Process streaming data."""
        for item in data.get("data", []):
            if item.get("service") != "LEVELONE_OPTIONS":
                continue
            
            for content in item.get("content", []):
                symbol = content.get("key")
                if not symbol:
                    continue
                
                quote = self._parse_quote(symbol, content)
                self._quotes[symbol] = quote
                
                # Emit to callbacks
                for cb in self._quote_callbacks:
                    try:
                        cb(quote)
                    except Exception as e:
                        logger.error(f"Callback error: {e}")
    
    def _parse_quote(self, symbol: str, data: dict) -> OptionQuote:
        """Parse raw data into OptionQuote."""
        # Parse symbol for type and strike
        parts = symbol.strip().split()[-1]
        opt_type = OptionType.CALL if "C" in parts else OptionType.PUT
        
        try:
            strike = int(parts[-8:]) / 1000
        except (ValueError, IndexError):
            strike = 0.0
        
        # Parse expiration
        exp_date = None
        if all(k in data for k in ("12", "23", "26")):
            m, d, y = data.get("12"), data.get("23"), data.get("26")
            if all(v != -1 for v in (m, d, y)):
                exp_date = f"{y}-{m:02d}-{d:02d}"
        
        return OptionQuote(
            symbol=symbol,
            strike=strike,
            option_type=opt_type,
            bid=data.get("2"),
            ask=data.get("3"),
            last=data.get("4"),
            volume=data.get("8"),
            open_interest=data.get("9"),
            iv=data.get("10"),
            net_change=data.get("19"),
            delta=data.get("28"),
            gamma=data.get("29"),
            theta=data.get("30"),
            vega=data.get("31"),
            exp_date=exp_date,
        )
    
    async def _keepalive_loop(self):
        """Send periodic heartbeats."""
        while True:
            await asyncio.sleep(30)
            msg = {
                "requests": [{
                    "service": "ADMIN",
                    "requestid": str(uuid.uuid4()),
                    "command": "QOS",
                    "SchwabClientCustomerId": self._credentials["customerId"],
                    "SchwabClientCorrelId": self._credentials["correlId"],
                    "parameters": {"qoslevel": "0"}
                }]
            }
            await self._ws.send(json.dumps(msg))
    
    async def _price_monitor_loop(self):
        """Monitor SPX price and update subscriptions."""
        while True:
            await asyncio.sleep(60)
            
            new_price = self._get_spx_price()
            if abs(new_price - self._underlying_price) >= self.strike_width:
                logger.info(f"🔄 SPX moved: {self._underlying_price} → {new_price}")
                
                new_symbols = self._get_option_symbols()
                to_add = [s for s in new_symbols if s not in self._current_symbols]
                
                if to_add:
                    await self._subscribe(to_add, command="ADD")
                
                self._current_symbols = new_symbols
                self._underlying_price = new_price
    
    def _emit_error(self, error: Exception):
        """Emit error to callbacks."""
        for cb in self._error_callbacks:
            try:
                cb(error)
            except Exception:
                pass


# =============================================================================
# CONVENIENCE FUNCTIONS
# =============================================================================

async def stream_quotes(
    token_file: str,
    callback: Callable[[OptionQuote], None],
    strike_range: int = 75,
):
    """
    Simple function to start streaming with a callback.
    
    Usage:
        async def handle(quote):
            print(quote.strike, quote.bid, quote.ask)
        
        await stream_quotes("./tokens.json", handle)
    """
    provider = SPXOptionsProvider(token_file=token_file, strike_range=strike_range)
    provider.on_quote(callback)
    await provider.start()


# =============================================================================
# EXAMPLE / TEST
# =============================================================================

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(message)s')
    
    def on_quote(q: OptionQuote):
        print(f"{q.option_type.value.upper()} {q.strike}: {q.bid}/{q.ask} Δ={q.delta}")
    
    provider = SPXOptionsProvider(token_file="./oauth_tokens.json")
    provider.on_quote(on_quote)
    
    try:
        asyncio.run(provider.start())
    except KeyboardInterrupt:
        print("\nStopped")
