"""
Trade Domain Model

Represents a trade (open, closed, or pending) with type safety and helper methods.
"""

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Optional
from uuid import UUID


@dataclass
class Trade:
    """
    Domain model for a trade.

    Supports both options (SPX, SPY) and direct instruments (futures like MES1, MNQ1).
    Provides type safety and helper properties for trade state and P&L.
    """

    # Primary key
    id: UUID

    # Required fields (all instrument types)
    opened_at: datetime
    ticker: str
    direction: str  # "bullish" or "bearish" (or "long"/"short")
    entry_price: Decimal
    trading_account: str

    # Instrument type discriminator
    instrument_type: str = "option"  # "option", "future", "stock"
    contract_multiplier: int = 100  # Options=100, MES=5, MNQ=2, stocks=1

    # Option-specific fields (None for futures/stocks)
    option_type: Optional[str] = None  # "call" or "put"
    strike: Optional[Decimal] = None
    entry_option_price: Optional[Decimal] = None

    # Entry greeks (optional, options only)
    entry_delta: Optional[Decimal] = None
    entry_time_value: Optional[Decimal] = None
    entry_iv: Optional[Decimal] = None
    entry_gamma: Optional[Decimal] = None

    # Risk management
    profit_target_pct: Optional[Decimal] = None
    stop_loss_pct: Optional[Decimal] = None
    stop_loss_option_price: Optional[Decimal] = None
    profit_target_option_price: Optional[Decimal] = None

    # SPX price-based exits
    target_mode: str = "option_pct"
    spx_profit_target: Optional[Decimal] = None
    spx_stop_loss: Optional[Decimal] = None
    breakeven_mode: str = "option_pct"
    spx_breakeven_price: Optional[Decimal] = None

    # Trade state
    status: str = "open"  # "open", "closed", "pending"
    breakeven_triggered: bool = False
    max_drawdown_pct: Decimal = field(default_factory=lambda: Decimal("0"))
    peak_pnl_pct: Decimal = field(default_factory=lambda: Decimal("0"))

    # Exit fields (None if still open)
    closed_at: Optional[datetime] = None
    exit_price: Optional[Decimal] = None
    exit_option_price: Optional[Decimal] = None
    exit_reason: Optional[str] = None
    underlying_pnl: Optional[Decimal] = None
    option_pnl_pct: Optional[Decimal] = None
    option_pnl_dollars: Optional[Decimal] = None
    exit_iv: Optional[Decimal] = None
    exit_gamma: Optional[Decimal] = None

    # Execution tracking
    management_mode: Optional[str] = None
    option_symbol: Optional[str] = None
    entry_order_id: Optional[str] = None
    exit_order_id: Optional[str] = None
    live: bool = False
    price_source: str = "simulated"
    manual: bool = False
    entry_price_mode: str = "market"
    limit_price: Optional[Decimal] = None

    # Metadata
    tags: str = ""
    config_snapshot: Optional[dict] = None
    trade_alert_confidence_id: Optional[UUID] = None

    # =========================================================================
    # State Properties
    # =========================================================================

    @property
    def is_open(self) -> bool:
        """Trade is currently open."""
        return self.status == "open"

    @property
    def is_closed(self) -> bool:
        """Trade has been closed."""
        return self.status == "closed"

    @property
    def is_pending(self) -> bool:
        """Trade is a pending limit order."""
        return self.status == "pending"

    @property
    def is_live(self) -> bool:
        """Trade was executed with a real broker."""
        return self.live

    @property
    def is_simulated(self) -> bool:
        """Trade is simulated (not live)."""
        return not self.live

    @property
    def is_manual(self) -> bool:
        """Trade was manually opened (not from an alert)."""
        return self.manual

    # =========================================================================
    # P&L Properties
    # =========================================================================

    @property
    def is_profitable(self) -> bool:
        """Trade closed with profit (only meaningful for closed trades)."""
        if self.option_pnl_pct is None:
            return False
        return self.option_pnl_pct > 0

    @property
    def is_loser(self) -> bool:
        """Trade closed with loss (only meaningful for closed trades)."""
        if self.option_pnl_pct is None:
            return False
        return self.option_pnl_pct < 0

    @property
    def is_breakeven(self) -> bool:
        """Trade closed at breakeven (only meaningful for closed trades)."""
        if self.option_pnl_pct is None:
            return False
        # Consider anything within ±1% as breakeven
        return -1 <= float(self.option_pnl_pct) <= 1

    @property
    def pnl_pct(self) -> Optional[Decimal]:
        """Alias for option_pnl_pct."""
        return self.option_pnl_pct

    @property
    def pnl_dollars(self) -> Optional[Decimal]:
        """Alias for option_pnl_dollars."""
        return self.option_pnl_dollars

    # =========================================================================
    # Instrument Type Properties
    # =========================================================================

    @property
    def is_option(self) -> bool:
        """Trade is an option (SPX, SPY)."""
        return self.instrument_type == "option"

    @property
    def is_future(self) -> bool:
        """Trade is a futures contract (MES1, MNQ1)."""
        return self.instrument_type == "future"

    @property
    def is_stock(self) -> bool:
        """Trade is a direct stock position."""
        return self.instrument_type == "stock"

    # =========================================================================
    # Option Properties (only meaningful for options)
    # =========================================================================

    @property
    def is_call(self) -> bool:
        """Trade is a call option (only for options)."""
        return self.option_type == "call" if self.option_type else False

    @property
    def is_put(self) -> bool:
        """Trade is a put option (only for options)."""
        return self.option_type == "put" if self.option_type else False

    @property
    def is_bullish(self) -> bool:
        """Trade direction is bullish."""
        if self.is_option:
            return self.direction == "long" and self.is_call
        # For futures/stocks, check direction directly
        return self.direction in ("bullish", "long")

    @property
    def is_bearish(self) -> bool:
        """Trade direction is bearish."""
        if self.is_option:
            return self.direction == "long" and self.is_put
        # For futures/stocks, check direction directly
        return self.direction in ("bearish", "short")

    # =========================================================================
    # Factory Methods
    # =========================================================================

    @classmethod
    def from_dict(cls, data: dict) -> "Trade":
        """
        Create a Trade from a database row dict.

        Handles type conversions and None values.
        Supports both options and direct instruments (futures/stocks).
        """
        return cls(
            id=data["id"],
            opened_at=data["opened_at"],
            ticker=data["ticker"],
            direction=data["direction"],
            entry_price=Decimal(str(data["entry_price"])),
            trading_account=data["trading_account"],
            # Instrument type fields
            instrument_type=data.get("instrument_type", "option"),
            contract_multiplier=data.get("contract_multiplier", 100),
            # Option-specific fields (nullable for non-options)
            option_type=data.get("option_type"),
            strike=Decimal(str(data["strike"])) if data.get("strike") else None,
            entry_option_price=Decimal(str(data["entry_option_price"]))
            if data.get("entry_option_price")
            else None,
            entry_delta=Decimal(str(data["entry_delta"])) if data.get("entry_delta") else None,
            entry_time_value=Decimal(str(data["entry_time_value"]))
            if data.get("entry_time_value")
            else None,
            entry_iv=Decimal(str(data["entry_iv"])) if data.get("entry_iv") else None,
            entry_gamma=Decimal(str(data["entry_gamma"])) if data.get("entry_gamma") else None,
            profit_target_pct=Decimal(str(data["profit_target_pct"]))
            if data.get("profit_target_pct")
            else None,
            stop_loss_pct=Decimal(str(data["stop_loss_pct"]))
            if data.get("stop_loss_pct")
            else None,
            stop_loss_option_price=Decimal(str(data["stop_loss_option_price"]))
            if data.get("stop_loss_option_price")
            else None,
            profit_target_option_price=Decimal(str(data["profit_target_option_price"]))
            if data.get("profit_target_option_price")
            else None,
            target_mode=data.get("target_mode", "option_pct"),
            spx_profit_target=Decimal(str(data["spx_profit_target"]))
            if data.get("spx_profit_target")
            else None,
            spx_stop_loss=Decimal(str(data["spx_stop_loss"]))
            if data.get("spx_stop_loss")
            else None,
            breakeven_mode=data.get("breakeven_mode", "option_pct"),
            spx_breakeven_price=Decimal(str(data["spx_breakeven_price"]))
            if data.get("spx_breakeven_price")
            else None,
            status=data.get("status", "open"),
            breakeven_triggered=data.get("breakeven_triggered", False),
            max_drawdown_pct=Decimal(str(data.get("max_drawdown_pct", 0) or 0)),
            peak_pnl_pct=Decimal(str(data.get("peak_pnl_pct", 0) or 0)),
            closed_at=data.get("closed_at"),
            exit_price=Decimal(str(data["exit_price"])) if data.get("exit_price") else None,
            exit_option_price=Decimal(str(data["exit_option_price"]))
            if data.get("exit_option_price")
            else None,
            exit_reason=data.get("exit_reason"),
            underlying_pnl=Decimal(str(data["underlying_pnl"]))
            if data.get("underlying_pnl")
            else None,
            option_pnl_pct=Decimal(str(data["option_pnl_pct"]))
            if data.get("option_pnl_pct")
            else None,
            option_pnl_dollars=Decimal(str(data["option_pnl_dollars"]))
            if data.get("option_pnl_dollars")
            else None,
            exit_iv=Decimal(str(data["exit_iv"])) if data.get("exit_iv") else None,
            exit_gamma=Decimal(str(data["exit_gamma"])) if data.get("exit_gamma") else None,
            management_mode=data.get("management_mode"),
            option_symbol=data.get("option_symbol"),
            entry_order_id=data.get("entry_order_id"),
            exit_order_id=data.get("exit_order_id"),
            live=data.get("live", False),
            price_source=data.get("price_source", "simulated"),
            manual=data.get("manual", False),
            entry_price_mode=data.get("entry_price_mode", "market"),
            limit_price=Decimal(str(data["limit_price"])) if data.get("limit_price") else None,
            tags=data.get("tags", ""),
            config_snapshot=data.get("config_snapshot"),
            trade_alert_confidence_id=data.get("trade_alert_confidence_id"),
        )

    def to_dict(self) -> dict:
        """Convert to dictionary for API responses."""
        return {
            "id": str(self.id),
            "opened_at": self.opened_at.isoformat(),
            "ticker": self.ticker,
            "direction": self.direction,
            "entry_price": float(self.entry_price),
            "trading_account": self.trading_account,
            # Instrument type fields
            "instrument_type": self.instrument_type,
            "contract_multiplier": self.contract_multiplier,
            # Option-specific fields (null for non-options)
            "option_type": self.option_type,
            "strike": float(self.strike) if self.strike else None,
            "entry_option_price": float(self.entry_option_price)
            if self.entry_option_price
            else None,
            "entry_delta": float(self.entry_delta) if self.entry_delta else None,
            "entry_time_value": float(self.entry_time_value) if self.entry_time_value else None,
            "entry_iv": float(self.entry_iv) if self.entry_iv else None,
            "entry_gamma": float(self.entry_gamma) if self.entry_gamma else None,
            "profit_target_pct": float(self.profit_target_pct) if self.profit_target_pct else None,
            "stop_loss_pct": float(self.stop_loss_pct) if self.stop_loss_pct else None,
            "target_mode": self.target_mode,
            "spx_profit_target": float(self.spx_profit_target) if self.spx_profit_target else None,
            "spx_stop_loss": float(self.spx_stop_loss) if self.spx_stop_loss else None,
            "breakeven_mode": self.breakeven_mode,
            "spx_breakeven_price": float(self.spx_breakeven_price)
            if self.spx_breakeven_price
            else None,
            "status": self.status,
            "breakeven_triggered": self.breakeven_triggered,
            "max_drawdown_pct": float(self.max_drawdown_pct),
            "peak_pnl_pct": float(self.peak_pnl_pct),
            "closed_at": self.closed_at.isoformat() if self.closed_at else None,
            "exit_price": float(self.exit_price) if self.exit_price else None,
            "exit_option_price": float(self.exit_option_price) if self.exit_option_price else None,
            "exit_reason": self.exit_reason,
            "underlying_pnl": float(self.underlying_pnl) if self.underlying_pnl else None,
            "option_pnl_pct": float(self.option_pnl_pct) if self.option_pnl_pct else None,
            "option_pnl_dollars": float(self.option_pnl_dollars)
            if self.option_pnl_dollars
            else None,
            "management_mode": self.management_mode,
            "live": self.live,
            "manual": self.manual,
            "tags": self.tags,
        }
