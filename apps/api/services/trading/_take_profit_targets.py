"""
Unified take-profit target collection and evaluation.

Normalizes all partial-exit target sources (key level TP, remainder TP,
manual scale-out) into a single priority-ordered list for the monitoring
service to evaluate in one loop.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

from domain.types import ExitSettingsDict, ResolvedKeyLevelTargetDict


@dataclass
class NormalizedTarget:
    """A take-profit target from any source, normalized for evaluation."""

    points: float  # Points from entry to trigger
    quantity: int  # Contracts to close (0 = all remaining)
    source: str  # "key_level" | "remainder" | "manual"
    exit_reason: str  # Full reason string for trade_exits
    filled: int  # Contracts already closed for this target
    level_name: str | None = None  # For KL TP display


def _strip_fvg_price_suffix(level_name: str) -> str:
    """Strip trailing price from FVG names for clean aggregation.

    e.g. "fvg_bull_25000.50" -> "fvg_bull"
    """
    if not level_name.startswith("fvg_"):
        return level_name
    parts = level_name.rsplit("_", 1)
    if len(parts) == 2:
        try:
            float(parts[1])
            return parts[0]
        except ValueError:
            pass
    return level_name


def collect_targets(
    exit_settings: ExitSettingsDict,
    initial_qty: int,
    remaining_qty: int,
) -> list[NormalizedTarget]:
    """
    Gather all partial-exit targets from exit_settings into a priority-ordered list.

    Priority order (matches existing behavior):
    1. Key Level TP (take_profit.key_level)
    2. Remainder TP (take_profit.remainder)
    3. Manual targets (scale_out.targets) - in list order

    Args:
        exit_settings: The trade's exit_settings dict
        initial_qty: Trade's initial quantity
        remaining_qty: Trade's current remaining quantity

    Returns:
        List of NormalizedTarget in evaluation priority order
    """
    targets: list[NormalizedTarget] = []

    tp = exit_settings.get("take_profit")
    if tp and isinstance(tp, dict):
        # 1. Key Level TP (resolved form has target_points)
        kl_raw = tp.get("key_level")
        if kl_raw and isinstance(kl_raw, dict) and "target_points" in kl_raw:
            kl = cast(ResolvedKeyLevelTargetDict, kl_raw)
            kl_qty = int(kl.get("quantity", 1))
            # KL TP uses a proxy: infer filled from quantity delta
            filled = initial_qty - remaining_qty
            level_name = kl.get("level_name", "key_level")
            reason_name = _strip_fvg_price_suffix(level_name)
            targets.append(
                NormalizedTarget(
                    points=float(kl["target_points"]),
                    quantity=kl_qty,
                    source="key_level",
                    exit_reason=f"key_level_tp:{reason_name}",
                    filled=filled,
                    level_name=level_name,
                )
            )

        # 2. Remainder TP
        remainder = tp.get("remainder")
        if remainder and isinstance(remainder, dict) and remainder.get("enabled"):
            raw_pts = remainder.get("points", 40.0)
            points = float(raw_pts) if isinstance(raw_pts, (int, float)) else 40.0
            raw_qty = remainder.get("quantity")
            qty = int(raw_qty) if isinstance(raw_qty, (int, float)) else 0
            targets.append(
                NormalizedTarget(
                    points=points,
                    quantity=qty,  # 0 = all remaining
                    source="remainder",
                    exit_reason="remainder_tp",
                    filled=0,
                )
            )

    # 3. Manual scale-out targets
    scale_out = exit_settings.get("scale_out")
    if scale_out and isinstance(scale_out, dict):
        raw_targets = scale_out.get("targets")
        if raw_targets and isinstance(raw_targets, list):
            for t in raw_targets:
                if not isinstance(t, dict):
                    continue
                raw_points = t.get("points")
                if not isinstance(raw_points, (int, float)):
                    continue
                raw_qty = t.get("quantity", 1)
                qty = int(raw_qty) if isinstance(raw_qty, (int, float)) else 1
                raw_filled = t.get("filled", 0)
                filled = int(raw_filled) if isinstance(raw_filled, (int, float)) else 0
                targets.append(
                    NormalizedTarget(
                        points=float(raw_points),
                        quantity=qty,
                        source="manual",
                        exit_reason="scale_out_tp",
                        filled=filled,
                    )
                )

    return targets
