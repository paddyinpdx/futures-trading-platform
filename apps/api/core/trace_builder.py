"""
Simple trace builder for qualification pipeline.

Replaces the complex FlowchartBuilder with a simple table-based format
showing Check | Effect for each qualification step.
"""

from dataclasses import dataclass, field


@dataclass
class QualificationTrace:
    """
    Tracks qualification steps in a simple table format.

    Example output:
    {
        "signal": {"direction": "bullish", "original_confidence": 75},
        "steps": [
            {"check": "Level Context", "effect": "+12 (4 levels)", "score_after": 87},
            {"check": "Near Support: Previous Day Low", "effect": "+15 (2.3 pts)", "score_after": 102},
        ],
        "result": {"action": "trade", "final_confidence": 146, "change": "+71"},
    }
    """

    direction: str
    original_confidence: int
    current_confidence: int = 0
    steps: list = field(default_factory=list)

    def __post_init__(self):
        self.current_confidence = self.original_confidence

    def add_step(self, check: str, effect: str, adjustment: int = 0):
        """
        Add a qualification step.

        Args:
            check: Description of what was checked (e.g., "Level Context")
            effect: Description of the effect (e.g., "+12 (4 levels)")
            adjustment: Confidence adjustment applied
        """
        self.current_confidence += adjustment
        self.steps.append(
            {
                "check": check,
                "effect": effect,
                "score_after": self.current_confidence,
            }
        )

    def add_blocker(self, check: str, reason: str):
        """
        Add a blocking step (trade rejected).

        Args:
            check: Description of what blocked the trade
            reason: Why it was blocked
        """
        self.steps.append(
            {
                "check": check,
                "effect": f"BLOCKED: {reason}",
                "score_after": self.current_confidence,
            }
        )

    def build(self, action: str) -> dict:
        """
        Build final trace.

        Args:
            action: "trade" or "skip"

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
