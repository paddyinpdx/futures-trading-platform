"""
Simple trace builder for qualification pipeline.

Tracks gate checks and operational steps in a table format:
Check | Effect | Against | Reported At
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
        "signal": {"direction": "bullish", "raw_score": 75},
        "steps": [
            {
                "check": "Ranging Market Gate",
                "effect": "Pass (TrendingUp)",
                "against": "MES1:price_structure",
                "reported_at": "2026-01-07T14:30:00Z"
            },
            {
                "check": "Market Hours",
                "effect": "Open for MES1",
                "against": None,
                "reported_at": None
            },
        ],
        "result": {"action": "qualified"},
    }
    """

    direction: str
    raw_score: int
    steps: list[QualificationStepDict] = field(default_factory=list)

    def add_step(
        self,
        check: str,
        effect: str,
        against: Optional[str] = None,
        reported_at: Optional[datetime] = None,
    ) -> None:
        """
        Add a qualification step.

        Args:
            check: Description of what was checked (e.g., "Ranging Market Gate")
            effect: Description of the effect (e.g., "Pass (TrendingUp)")
            against: The metric being checked in format "ticker:name" (e.g., "MES1:price_structure")
            reported_at: When the metric was last updated
        """
        self.steps.append(
            {
                "check": check,
                "effect": effect,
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
        Add a blocking step (trade rejected by gate).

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
                "against": against,
                "reported_at": reported_at.isoformat() if reported_at else None,
            }
        )

    def build(self, action: str) -> QualificationTraceDict:
        """
        Build final trace.

        Args:
            action: "qualified", "disqualified", or "confirmation_required"

        Returns:
            Complete trace dict with signal, steps, and result
        """
        return {
            "signal": {
                "direction": self.direction,
                "raw_score": self.raw_score,
            },
            "steps": self.steps,
            "result": {
                "action": action,
            },
        }
