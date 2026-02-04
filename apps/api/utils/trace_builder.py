"""
Simple trace builder for qualification pipeline.

Replaces the complex FlowchartBuilder with a simple table-based format
showing Check | Effect | Against | Reported At for each qualification step.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from domain.types import QualificationStepDict, QualificationTraceDict


@dataclass
class QualificationTrace:
    """
    Tracks qualification steps in a simple table format.

    Example output:
    {
        "signal": {"direction": "bullish", "original_confidence": 75},
        "steps": [
            {
                "check": "Level Context",
                "effect": "+12 (4 levels)",
                "score_after": 87,
                "against": None,
                "reported_at": None
            },
            {
                "check": "Near Support: Previous Day Low",
                "effect": "+15 (2.3 pts)",
                "score_after": 102,
                "against": "SPX:PrevLow",
                "reported_at": "2026-01-07T14:30:00Z"
            },
        ],
        "result": {"action": "qualified", "final_confidence": 146, "change": "+71"},
    }
    """

    direction: str
    original_confidence: int
    current_confidence: int = 0
    steps: list[QualificationStepDict] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.current_confidence = self.original_confidence

    def add_step(
        self,
        check: str,
        effect: str,
        adjustment: int = 0,
        against: Optional[str] = None,
        reported_at: Optional[datetime] = None,
    ) -> None:
        """
        Add a qualification step.

        Args:
            check: Description of what was checked (e.g., "Level Context")
            effect: Description of the effect (e.g., "+12 (4 levels)")
            adjustment: Confidence adjustment applied
            against: The metric being checked in format "ticker:name" (e.g., "SPX:VWAP")
            reported_at: When the metric was last updated
        """
        self.current_confidence += adjustment
        self.steps.append(
            {
                "check": check,
                "effect": effect,
                "score_after": self.current_confidence,
                "against": against,
                "reported_at": reported_at.isoformat() if reported_at else None,
            }
        )

    def add_blocker(
        self,
        check: str,
        reason: str,
        against: Optional[str] = None,
        reported_at: Optional[datetime] = None,
    ) -> None:
        """
        Add a blocking step (trade rejected).

        Args:
            check: Description of what blocked the trade
            reason: Why it was blocked
            against: The metric being checked in format "ticker:name"
            reported_at: When the metric was last updated
        """
        self.steps.append(
            {
                "check": check,
                "effect": f"BLOCKED: {reason}",
                "score_after": self.current_confidence,
                "against": against,
                "reported_at": reported_at.isoformat() if reported_at else None,
            }
        )

    def build(self, action: str) -> QualificationTraceDict:
        """
        Build final trace.

        Args:
            action: "qualified" or "disqualified"

        Returns:
            Complete trace dict with signal, steps, and result
        """
        change = self.current_confidence - self.original_confidence
        return {
            "signal": {
                "direction": self.direction,
                "original_confidence": self.original_confidence,
            },
            "steps": self.steps,
            "result": {
                "action": action,
                "final_confidence": self.current_confidence,
                "change": f"{change:+d}",
            },
        }
