"""
TradeAlert Domain Model

Represents a trade alert from TradingView indicators.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Optional
from uuid import UUID


@dataclass
class TradeAlert:
    """
    Domain model for a trade alert.

    Trade alerts are actionable signals from TradingView indicators
    (e.g., reversal alerts, pin bar alerts).
    """

    # Primary key
    id: UUID

    # Required fields
    created_at: datetime
    ticker: str
    source: str  # Indicator name/version
    direction: str  # "bullish" or "bearish"
    price: Decimal
    tv_alert_message: str

    # Optional fields
    icons: Optional[str] = None

    # Joined qualification data (optional, from trade_alert_qualifications)
    raw_score: Optional[int] = None
    qualified_score: Optional[int] = None
    qualification_tags: Optional[str] = None
    qualification_id: Optional[UUID] = None
    trade_skip_reason: Optional[str] = None

    # Computed field (derived from existence of trade)
    traded: bool = False

    # =========================================================================
    # State Properties
    # =========================================================================

    @property
    def is_bullish(self) -> bool:
        """Alert direction is bullish."""
        return self.direction == "bullish"

    @property
    def is_bearish(self) -> bool:
        """Alert direction is bearish."""
        return self.direction == "bearish"

    @property
    def was_traded(self) -> bool:
        """Alert triggered a trade."""
        return self.traded

    @property
    def has_raw_score(self) -> bool:
        """Alert has qualification data (raw_score is set)."""
        return self.raw_score is not None

    # =========================================================================
    # Score Properties
    # =========================================================================

    @property
    def score_adjustment(self) -> Optional[int]:
        """
        Difference between qualified and raw score.

        Positive means score was increased, negative means decreased.
        """
        if self.raw_score is None or self.qualified_score is None:
            return None
        return self.qualified_score - self.raw_score

    @property
    def was_upgraded(self) -> bool:
        """Alert was upgraded (qualified_score > raw_score)."""
        adj = self.score_adjustment
        return adj is not None and adj > 0

    @property
    def was_downgraded(self) -> bool:
        """Alert was downgraded (qualified_score < raw_score)."""
        adj = self.score_adjustment
        return adj is not None and adj < 0

    @property
    def tags_list(self) -> list[str]:
        """Qualification tags as a list."""
        if not self.qualification_tags:
            return []
        return [t.strip() for t in self.qualification_tags.split(",") if t.strip()]

    # =========================================================================
    # Factory Methods
    # =========================================================================

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TradeAlert":  # type: ignore[explicit-any]  # DB row with joined fields
        """
        Create a TradeAlert from a database row dict.

        Handles type conversions and optional qualification join data.
        """
        return cls(
            id=data["id"],
            created_at=data["created_at"],
            ticker=data["ticker"],
            source=data["source"],
            direction=data["direction"],
            price=Decimal(str(data["price"])),
            tv_alert_message=data["tv_alert_message"],
            icons=data.get("icons"),
            raw_score=data.get("raw_score"),
            qualified_score=data.get("qualified_score"),
            qualification_tags=data.get("tags"),
            # Support both old and new field names during transition
            qualification_id=data.get("trade_alert_qualification_id")
            or data.get("qualification_id"),
            trade_skip_reason=data.get("trade_skip_reason"),
            traded=data.get("traded", False),
        )

    def to_dict(self) -> dict[str, Any]:  # type: ignore[explicit-any]  # API response with mixed types
        """Convert to dictionary for API responses."""
        result = {
            "id": str(self.id),
            "created_at": self.created_at.isoformat(),
            "ticker": self.ticker,
            "source": self.source,
            "direction": self.direction,
            "price": float(self.price),
            "tv_alert_message": self.tv_alert_message,
            "icons": self.icons,
            "traded": self.traded,
            "trade_skip_reason": self.trade_skip_reason,
        }

        # Include qualification data if available
        if self.has_raw_score:
            result["raw_score"] = self.raw_score
            result["qualified_score"] = self.qualified_score
            result["qualification_tags"] = self.tags_list
            result["score_adjustment"] = self.score_adjustment

        return result
