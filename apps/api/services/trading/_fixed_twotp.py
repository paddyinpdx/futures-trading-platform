"""Fixed two-target TP helper.

Builds [tp1, tp2] target dicts at fixed point distances from entry.
Mutually exclusive with KL TP scanning at the schema level via
TakeProfitSettings.model_validator.
"""

from typing import Optional

from domain.types import FixedTwoTpSettingsDict, TargetDict


def build_fixed_twotp_targets(
    fixed_twotp_cfg: FixedTwoTpSettingsDict,
    entry_price: float,
    direction: str,
) -> list[TargetDict]:
    """Return [tp1, tp2] target dicts from a fixed_twotp config block.

    Pre-conditions: caller has verified fixed_twotp_cfg["enabled"] is true.
    Fields are populated by Pydantic from FixedTwoTpSettings, so defaults
    don't need to be re-specified here.
    """
    is_long = direction in ("long", "bullish")
    tp1_pts = float(fixed_twotp_cfg["tp1_pts"])
    tp1_qty = int(fixed_twotp_cfg["tp1_qty"])
    tp2_pts = float(fixed_twotp_cfg["tp2_pts"])
    tp2_qty = int(fixed_twotp_cfg["tp2_qty"])
    tp1_price = entry_price + tp1_pts if is_long else entry_price - tp1_pts
    tp2_price = entry_price + tp2_pts if is_long else entry_price - tp2_pts
    return [
        TargetDict(
            points=tp1_pts,
            quantity=tp1_qty,
            level="fixed_tp1",
            origin="auto",
            status="pending",
            level_price=tp1_price,
        ),
        TargetDict(
            points=tp2_pts,
            quantity=tp2_qty,
            level="fixed_tp2",
            origin="auto",
            status="pending",
            level_price=tp2_price,
        ),
    ]


def get_fixed_twotp_cfg(
    take_profit: object,
) -> Optional[FixedTwoTpSettingsDict]:
    """Return the fixed_twotp config block when enabled, else None."""
    if not isinstance(take_profit, dict):
        return None
    ftp = take_profit.get("fixed_twotp")
    if isinstance(ftp, dict) and ftp.get("enabled"):
        return ftp  # type: ignore[return-value]
    return None
