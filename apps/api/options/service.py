"""
Options Service for Keryx

Unified interface for option pricing that:
- Uses live Schwab data during market hours
- Falls back to simulator when market is closed
- Stores quotes to Postgres for backtesting
"""

import asyncio
import logging
from datetime import datetime, time, date
from decimal import Decimal
from typing import Optional, Dict, Callable, List
from dataclasses import dataclass, field
import pytz
from utils.notify import notify
from options.provider import (
    SPXOptionsProvider,
    OptionQuote as SchwabQuote,
    OptionType,
)

# Import your existing simulator - adjust filename if needed
try:
    from options_simulator import ZeroDTESimulator, OptionQuote as SimQuote
except ImportError:
    # Try alternate name if your file is named differently
    from zeroDTE_simulator import ZeroDTESimulator, OptionQuote as SimQuote

logger = logging.getLogger("keryx.options")

PT = pytz.timezone("America/Los_Angeles")


@dataclass
class OptionPrice:
    """
    Unified option price - works with both live and simulated data.
    """
    symbol: Optional[str]
    option_type: str  # 'call' or 'put'
    strike: Decimal
    underlying_price: Decimal

    # Prices
    bid: Optional[Decimal] = None
    ask: Optional[Decimal] = None
    mid: Optional[Decimal] = None
    last: Optional[Decimal] = None

    # Greeks
    delta: Optional[Decimal] = None
    gamma: Optional[Decimal] = None
    theta: Optional[Decimal] = None
    vega: Optional[Decimal] = None
    iv: Optional[Decimal] = None

    # Metadata
    is_live: bool = False
    timestamp: datetime = field(default_factory=datetime.now)
    minutes_to_expiry: Optional[int] = None

    @property
    def price(self) -> Decimal:
        """Best available price (mid, then last, then bid/ask average)."""
        if self.mid:
            return self.mid
        if self.last:
            return Decimal(str(self.last))
        if self.bid and self.ask:
            return (Decimal(str(self.bid)) + Decimal(str(self.ask))) / 2
        return Decimal("0")

    @classmethod
    def from_schwab(cls, quote: SchwabQuote, underlying: float) -> 'OptionPrice':
        """Convert Schwab quote to unified OptionPrice."""
        mid = None
        if quote.bid is not None and quote.ask is not None:
            mid = Decimal(str((quote.bid + quote.ask) / 2))

        return cls(
            symbol=quote.symbol,
            option_type=quote.option_type.value,
            strike=Decimal(str(quote.strike)),
            underlying_price=Decimal(str(underlying)),
            bid=Decimal(str(quote.bid)) if quote.bid else None,
            ask=Decimal(str(quote.ask)) if quote.ask else None,
            mid=mid,
            last=Decimal(str(quote.last)) if quote.last else None,
            delta=Decimal(str(quote.delta)) if quote.delta else None,
            gamma=Decimal(str(quote.gamma)) if quote.gamma else None,
            theta=Decimal(str(quote.theta)) if quote.theta else None,
            vega=Decimal(str(quote.vega)) if quote.vega else None,
            iv=Decimal(str(quote.iv)) if quote.iv else None,
            is_live=True,
            timestamp=quote.timestamp,
        )

    @classmethod
    def from_simulator(cls, quote: SimQuote) -> 'OptionPrice':
        """Convert simulator quote to unified OptionPrice."""
        return cls(
            symbol=None,
            option_type=quote.option_type,
            strike=quote.strike,
            underlying_price=quote.underlying_price,
            mid=quote.price,
            delta=quote.delta,
            is_live=False,
            minutes_to_expiry=quote.minutes_to_expiry,
        )


class OptionsService:
    """
    Unified options service for Keryx.

    Usage:
        service = OptionsService(token_file="/app/data/schwab_tokens.json")
        await service.start()

        # Get ATM option for a signal
        price = service.get_atm_option(6050.0, "bullish")

        # Calculate P&L
        pnl = service.calculate_pnl(entry_price, current_underlying, option_type, strike)
    """

    MARKET_OPEN = time(6, 30)  # 6:30 AM PT
    MARKET_CLOSE = time(13, 0)  # 1:00 PM PT (0DTE expiry)

    def __init__(
            self,
            token_file: str = "/app/data/schwab_tokens.json",
            db_pool=None,
            base_extrinsic: float = 4.0,
    ):
        self.token_file = token_file
        self.db_pool = db_pool

        # Live data provider
        self._provider: Optional[SPXOptionsProvider] = None
        self._stream_task: Optional[asyncio.Task] = None

        # Fallback simulator
        self._simulator = ZeroDTESimulator(base_extrinsic=base_extrinsic)

        # Quote cache
        self._quotes: Dict[str, SchwabQuote] = {}
        self._underlying_price: float = 0
        self._last_update: Optional[datetime] = None

        # Callbacks for quote updates
        self._callbacks: List[Callable[[OptionPrice], None]] = []

    @property
    def is_market_open(self) -> bool:
        """Check if market is currently open."""
        now = datetime.now(PT).time()
        today = datetime.now(PT).weekday()

        # Closed on weekends
        if today >= 5:
            return False

        return self.MARKET_OPEN <= now <= self.MARKET_CLOSE

    @property
    def is_streaming(self) -> bool:
        """Check if live streaming is active."""
        return (
                self._provider is not None
                and self._provider.is_connected
                and len(self._quotes) > 0
        )

    @property
    def underlying_price(self) -> float:
        """Get current SPX price."""
        if self._provider and self._underlying_price > 0:
            return self._underlying_price
        return 0

    def on_quote(self, callback: Callable[[OptionPrice], None]):
        """Register callback for quote updates."""
        self._callbacks.append(callback)

    async def start(self):
        """Start the options service."""
        if not self.is_market_open:
            logger.info("Market closed - streaming will start when market opens")
            notify("Market closed, Schwab streaming on standby")
            return

        try:
            self._provider = SPXOptionsProvider(token_file=self.token_file)
            self._provider.on_quote(self._handle_quote)

            self._stream_task = asyncio.create_task(self._provider.start())
            logger.info("Options streaming started")

        except Exception as e:
            logger.error(f"Failed to start options streaming: {e}")
            notify("Failed to start Schwab streaming, using simulator")
            logger.info("Falling back to simulator")

    def stop(self):
        """Stop the options service."""
        if self._provider:
            self._provider.stop()
        if self._stream_task:
            self._stream_task.cancel()
        logger.info("Options service stopped")

    def _handle_quote(self, quote: SchwabQuote):
        """Handle incoming quote from Schwab."""
        self._quotes[quote.symbol] = quote
        self._underlying_price = self._provider.underlying_price
        self._last_update = datetime.now()

        # Convert and emit to callbacks
        unified = OptionPrice.from_schwab(quote, self._underlying_price)
        for cb in self._callbacks:
            try:
                cb(unified)
            except Exception as e:
                logger.error(f"Quote callback error: {e}")

        # Store to database
        if self.db_pool:
            asyncio.create_task(self._store_quote(unified))

    async def _store_quote(self, price: OptionPrice):
        """Store quote to Postgres for backtesting."""
        try:
            if not self.db_pool:
                return
            async with self.db_pool.acquire() as conn:
                await conn.execute("""
                                   INSERT INTO option_quotes
                                   (timestamp, symbol, option_type, strike, underlying_price,
                                    bid, ask, mid, last, delta, gamma, theta, vega, iv)
                                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
                                   """,
                                   price.timestamp,
                                   price.symbol,
                                   price.option_type,
                                   float(price.strike),
                                   float(price.underlying_price),
                                   float(price.bid) if price.bid else None,
                                   float(price.ask) if price.ask else None,
                                   float(price.mid) if price.mid else None,
                                   float(price.last) if price.last else None,
                                   float(price.delta) if price.delta else None,
                                   float(price.gamma) if price.gamma else None,
                                   float(price.theta) if price.theta else None,
                                   float(price.vega) if price.vega else None,
                                   float(price.iv) if price.iv else None,
                                   )
        except Exception as e:
            logger.error(f"Failed to store quote: {e}")

    def get_atm_option(
            self,
            underlying: float,
            direction: str,
            current_time: Optional[time] = None
    ) -> OptionPrice:
        """
        Get ATM option for a direction.

        Uses live data if streaming, otherwise falls back to simulator.

        Args:
            underlying: Current SPX price
            direction: 'bullish' (call) or 'bearish' (put)
            current_time: Override time (for backtesting)

        Returns:
            OptionPrice with best available data
        """
        option_type = "call" if direction == "bullish" else "put"
        strike = self._round_to_strike(underlying)

        # Try live data first
        if self.is_streaming:
            quote = self._find_quote(strike, option_type)
            if quote:
                return OptionPrice.from_schwab(quote, self._underlying_price)

        # Fall back to simulator
        logger.debug(f"Using simulator for {strike} {option_type}")
        current_time = current_time or datetime.now(PT).time()
        sim_quote = self._simulator.price_option(
            underlying=Decimal(str(underlying)),
            strike=Decimal(str(strike)),
            option_type=option_type,
            current_time=current_time,
        )
        return OptionPrice.from_simulator(sim_quote)

    def get_option(
            self,
            strike: float,
            option_type: str,
            underlying: Optional[float] = None,
            current_time: Optional[time] = None,
    ) -> OptionPrice:
        """
        Get option at specific strike.

        Args:
            strike: Strike price
            option_type: 'call' or 'put'
            underlying: SPX price (uses cached if not provided)
            current_time: Override time (for backtesting)
        """
        underlying = underlying or self._underlying_price or 6000.0

        # Try live data first
        if self.is_streaming:
            quote = self._find_quote(strike, option_type)
            if quote:
                return OptionPrice.from_schwab(quote, self._underlying_price)

        # Fall back to simulator
        current_time = current_time or datetime.now(PT).time()
        sim_quote = self._simulator.price_option(
            underlying=Decimal(str(underlying)),
            strike=Decimal(str(strike)),
            option_type=option_type,
            current_time=current_time,
        )
        return OptionPrice.from_simulator(sim_quote)

    def calculate_pnl(
            self,
            entry_price: Decimal,
            strike: float,
            option_type: str,
            current_underlying: float,
            current_time: Optional[time] = None,
    ) -> dict:
        """
        Calculate P&L for an open position.

        Args:
            entry_price: Option price at entry
            strike: Option strike
            option_type: 'call' or 'put'
            current_underlying: Current SPX price
            current_time: Override time

        Returns:
            Dict with P&L metrics
        """
        current = self.get_option(
            strike=strike,
            option_type=option_type,
            underlying=current_underlying,
            current_time=current_time,
        )

        price_change = current.price - entry_price
        pnl_pct = (price_change / entry_price * 100) if entry_price > 0 else Decimal("0")

        return {
            "current_price": current.price,
            "entry_price": entry_price,
            "price_change": price_change,
            "pnl_pct": pnl_pct,
            "is_live": current.is_live,
            "current_delta": current.delta,
            "bid": current.bid,
            "ask": current.ask,
        }

    def _round_to_strike(self, price: float) -> float:
        """Round to nearest 5-point strike."""
        return round(price / 5) * 5

    def _find_quote(self, strike: float, option_type: str) -> Optional[SchwabQuote]:
        """Find a quote in cache by strike and type."""
        target_type = OptionType.CALL if option_type == "call" else OptionType.PUT

        for quote in self._quotes.values():
            if quote.strike == strike and quote.option_type == target_type:
                return quote

        return None

    def get_chain_snapshot(self) -> Dict[float, Dict[str, OptionPrice]]:
        """
        Get current option chain as dict.

        Returns:
            {strike: {"call": OptionPrice, "put": OptionPrice}, ...}
        """
        chain = {}

        for quote in self._quotes.values():
            strike = quote.strike
            if strike not in chain:
                chain[strike] = {}

            opt_type = quote.option_type.value
            chain[strike][opt_type] = OptionPrice.from_schwab(quote, self._underlying_price)

        return dict(sorted(chain.items()))


# =============================================================================
# Database Schema
# =============================================================================

QUOTES_TABLE_SQL = """
                   CREATE TABLE IF NOT EXISTS option_quotes \
                   ( \
                       id               SERIAL PRIMARY KEY, \
                       timestamp        TIMESTAMPTZ    NOT NULL, \
                       symbol           VARCHAR(50), \
                       option_type      VARCHAR(4)     NOT NULL, \
                       strike           DECIMAL(10, 2) NOT NULL, \
                       underlying_price DECIMAL(10, 2) NOT NULL, \
                       bid              DECIMAL(10, 2), \
                       ask              DECIMAL(10, 2), \
                       mid              DECIMAL(10, 2), \
                       last             DECIMAL(10, 2), \
                       delta            DECIMAL(6, 4), \
                       gamma            DECIMAL(6, 4), \
                       theta            DECIMAL(6, 4), \
                       vega             DECIMAL(6, 4), \
                       iv               DECIMAL(6, 4), \
                       created_at       TIMESTAMPTZ DEFAULT NOW()
                   );

                   CREATE INDEX IF NOT EXISTS idx_quotes_quote_time ON option_quotes (quote_time);
                   CREATE INDEX IF NOT EXISTS idx_quotes_strike_type ON option_quotes (strike, option_type);
                   CREATE INDEX IF NOT EXISTS idx_quotes_symbol ON option_quotes (symbol); \
                   """
