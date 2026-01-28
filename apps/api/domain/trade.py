"""
Trade Domain Model

Represents a trade (open, closed, or pending) with type safety and helper methods.
Supports futures (MES1, MNQ1) and stocks/ETFs (SPY, QQQ).
"""

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Optional

from domain.types import JsonValue
from uuid import UUID


@dataclass
class Trade:
    """
    Domain model for a trade.

    Supports futures (MES1, MNQ1) and stocks/ETFs (SPY, QQQ).
    Provides type safety and helper properties for trade state and P&L.
    """

    # Primary key
    id: UUID

    # Required fields
    opened_at: datetime
    ticker: str
    direction: str  # "long" or "short"
    entry_price: Decimal
    trading_account: str

    # Quantity (number of contracts/shares)
    quantity: int = 1

    # Price-based exits (extracted from exit_settings JSONB)
    price_profit_target: Optional[Decimal] = None
    price_stop_loss: Optional[Decimal] = None
    breakeven_mode: str = "price_pct"  # "price_pct" or "price_level"
    price_breakeven: Optional[Decimal] = None

    # Trade state
    status: str = "open"  # "open", "closed", "pending"
    breakeven_triggered: bool = False
    max_drawdown_pct: Decimal = field(default_factory=lambda: Decimal("0"))
    peak_pnl_pct: Decimal = field(default_factory=lambda: Decimal("0"))

    # Exit fields (None if still open)
    closed_at: Optional[datetime] = None
    exit_price: Optional[Decimal] = None
    exit_reason: Optional[str] = None
    pnl_pct: Optional[Decimal] = None
    pnl_dollars: Optional[Decimal] = None

    # Execution tracking
    entry_order_id: Optional[str] = None
    live: bool = False
    price_source: str = "simulated"
    manual: bool = False
    limit_price: Optional[Decimal] = None

    # EMA tracking
    ema_reclaimed: bool = False
    ema_reclaim_start: Optional[datetime] = None

    # Metadata
    tags: str = ""
    config_snapshot: Optional[JsonValue] = None
    trade_alert_qualification_id: Optional[UUID] = None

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
        if self.pnl_pct is None:
            return False
        return self.pnl_pct > 0

    @property
    def is_loser(self) -> bool:
        """Trade closed with loss (only meaningful for closed trades)."""
        if self.pnl_pct is None:
            return False
        return self.pnl_pct < 0

    @property
    def is_breakeven(self) -> bool:
        """Trade closed at breakeven (only meaningful for closed trades)."""
        if self.pnl_pct is None:
            return False
        # Consider anything within ±1% as breakeven
        return -1 <= float(self.pnl_pct) <= 1

    # =========================================================================
    # Instrument Type Properties (derived from ticker)
    # =========================================================================

    @property
    def is_future(self) -> bool:
        """Trade is a futures contract (MES1, MNQ1)."""
        from utils.instruments import is_futures_ticker

        return is_futures_ticker(self.ticker)

    @property
    def is_stock(self) -> bool:
        """Trade is a stock/ETF position (SPY, QQQ)."""
        from utils.instruments import is_stocks_ticker

        return is_stocks_ticker(self.ticker)

    @property
    def contract_multiplier(self) -> int:
        """Get contract multiplier from ticker (MES=5, MNQ=2, stocks=1)."""
        from utils.instruments import get_contract_multiplier

        return get_contract_multiplier(self.ticker)

    # =========================================================================
    # Direction Properties
    # =========================================================================

    @property
    def is_bullish(self) -> bool:
        """Trade direction is bullish (long)."""
        return self.direction in ("bullish", "long")

    @property
    def is_bearish(self) -> bool:
        """Trade direction is bearish (short)."""
        return self.direction in ("bearish", "short")

    # =========================================================================
    # Factory Methods
    # =========================================================================

    @classmethod
    def _extract_exit_setting(
        cls, exit_settings: Optional[JsonValue], path: str
    ) -> Optional[Decimal]:
        """Extract a price from exit_settings JSONB.

        Args:
            exit_settings: Parsed exit_settings dict
            path: Path like "stop_loss.static_price"

        Returns:
            The price as Decimal, or None if not found
        """
        if not exit_settings:
            return None
        parts = path.split(".")
        current: Any = exit_settings  # type: ignore[explicit-any]  # Config traversal
        for part in parts:
            if isinstance(current, dict):
                current = current.get(part)
            else:
                return None
        if current is not None:
            return Decimal(str(current))
        return None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Trade":  # type: ignore[explicit-any]  # DB row with joined fields
        """
        Create a Trade from a database row dict.

        Handles type conversions and None values.
        Exit prices are extracted from exit_settings JSONB.
        """
        import json

        # Normalize direction (support both old and new values)
        direction = data["direction"]
        if direction == "bullish":
            direction = "long"
        elif direction == "bearish":
            direction = "short"

        # Parse exit_settings JSONB
        exit_settings = data.get("exit_settings")
        if isinstance(exit_settings, str):
            try:
                exit_settings = json.loads(exit_settings)
            except (json.JSONDecodeError, TypeError):
                exit_settings = None

        return cls(
            id=data["id"],
            opened_at=data["opened_at"],
            ticker=data["ticker"],
            direction=direction,
            entry_price=Decimal(str(data["entry_price"])),
            trading_account=data["trading_account"],
            quantity=data.get("quantity", 1),
            # Price-based exits (from exit_settings JSONB)
            price_profit_target=cls._extract_exit_setting(
                exit_settings, "take_profit.static_price"
            ),
            price_stop_loss=cls._extract_exit_setting(exit_settings, "stop_loss.static_price"),
            breakeven_mode=exit_settings.get("breakeven", {}).get("mode", "price_pct")
            if exit_settings
            else "price_pct",
            price_breakeven=cls._extract_exit_setting(exit_settings, "breakeven.static_price"),
            # Trade state
            status=data.get("status", "open"),
            breakeven_triggered=data.get("breakeven_triggered", False),
            max_drawdown_pct=Decimal(str(data.get("max_drawdown_pct", 0) or 0)),
            peak_pnl_pct=Decimal(str(data.get("peak_pnl_pct", 0) or 0)),
            # Exit fields
            closed_at=data.get("closed_at"),
            exit_price=Decimal(str(data["exit_price"])) if data.get("exit_price") else None,
            exit_reason=data.get("exit_reason"),
            pnl_pct=Decimal(str(data["pnl_pct"])) if data.get("pnl_pct") else None,
            pnl_dollars=Decimal(str(data["pnl_dollars"])) if data.get("pnl_dollars") else None,
            # Execution tracking
            entry_order_id=data.get("entry_order_id"),
            live=data.get("live", False),
            price_source=data.get("price_source", "simulated"),
            manual=data.get("manual", False),
            limit_price=Decimal(str(data["limit_price"])) if data.get("limit_price") else None,
            # EMA tracking
            ema_reclaimed=data.get("ema_reclaimed", False),
            ema_reclaim_start=data.get("ema_reclaim_start"),
            # Metadata
            tags=data.get("tags", ""),
            config_snapshot=data.get("config_snapshot"),
            trade_alert_qualification_id=data.get("trade_alert_qualification_id")
            or data.get("trade_alert_confidence_id"),
        )

    def to_dict(self) -> dict[str, Any]:  # type: ignore[explicit-any]  # API response with mixed types
        """Convert to dictionary for API responses."""
        from utils.instruments import get_instrument_type

        return {
            "id": str(self.id),
            "opened_at": self.opened_at.isoformat(),
            "ticker": self.ticker,
            "direction": self.direction,
            "entry_price": float(self.entry_price),
            "trading_account": self.trading_account,
            # Instrument info (derived from ticker)
            "instrument_type": get_instrument_type(self.ticker),
            "contract_multiplier": self.contract_multiplier,
            "quantity": self.quantity,
            # Price-based exits
            "price_profit_target": float(self.price_profit_target)
            if self.price_profit_target
            else None,
            "price_stop_loss": float(self.price_stop_loss) if self.price_stop_loss else None,
            "breakeven_mode": self.breakeven_mode,
            "price_breakeven": float(self.price_breakeven) if self.price_breakeven else None,
            # Trade state
            "status": self.status,
            "breakeven_triggered": self.breakeven_triggered,
            "max_drawdown_pct": float(self.max_drawdown_pct),
            "peak_pnl_pct": float(self.peak_pnl_pct),
            # Exit fields
            "closed_at": self.closed_at.isoformat() if self.closed_at else None,
            "exit_price": float(self.exit_price) if self.exit_price else None,
            "exit_reason": self.exit_reason,
            "pnl_pct": float(self.pnl_pct) if self.pnl_pct else None,
            "pnl_dollars": float(self.pnl_dollars) if self.pnl_dollars else None,
            # Execution tracking
            "live": self.live,
            "manual": self.manual,
            "tags": self.tags,
        }
