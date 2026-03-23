"""
Unified take-profit target collection and evaluation.

Reads from the flat `targets[]` list in exit_settings and returns
pending targets for the monitoring service to evaluate.
"""

from __future__ import annotations

from dataclasses import dataclass

from domain.types import ExitSettingsDict


@dataclass
class NormalizedTarget:
    """A take-profit target normalized for evaluation."""

    points: float  # Points from entry to trigger
    quantity: int  # Contracts to close (0 = all remaining)
    exit_reason: str  # e.g. "tp:rvw_w", "tp:custom", "tp:remainder"
    level: str  # Level identifier for consumption matching
    level_tvid: str | None = None  # Zone TVID for FVG boundary targets
    order_id: str | None = None  # IBKR limit order ID (skip software check if set)


def collect_targets(
    exit_settings: ExitSettingsDict,
    remaining_qty: int,
) -> list[NormalizedTarget]:
    """
    Gather pending take-profit targets from exit_settings.targets[].

    Skips targets with status "filled". Returns targets in list order
    (sorted ascending by points at write time).

    Args:
        exit_settings: The trade's exit_settings dict
        remaining_qty: Trade's current remaining quantity

    Returns:
        List of NormalizedTarget in evaluation order (closest first)
    """
    raw_targets = exit_settings.get("targets")
    if not raw_targets or not isinstance(raw_targets, list):
        return []

    result: list[NormalizedTarget] = []
    for t in raw_targets:
        if not isinstance(t, dict):
            continue

        # Skip filled targets
        if t.get("status") == "filled":
            continue

        raw_points = t.get("points")
        if not isinstance(raw_points, (int, float)):
            continue

        raw_qty = t.get("quantity", 0)
        qty = int(raw_qty) if isinstance(raw_qty, (int, float)) else 0

        level = t.get("level", "custom")
        effective_qty = remaining_qty if qty == 0 else qty

        result.append(
            NormalizedTarget(
                points=float(raw_points),
                quantity=effective_qty,
                exit_reason=f"tp:{level}",
                level=level,
                level_tvid=t.get("tvid"),
                order_id=t.get("order_id"),
            )
        )

    return result
