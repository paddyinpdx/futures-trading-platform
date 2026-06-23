"""
Placeholder TP constants and target-padding helper.

Every IBKR bracket Keryx places has exactly 2 TP children (parent + stop + 2 TPs).
When the user (or profile) provides fewer than 2 real targets, placeholder targets
at unreachable points are used to fill the bracket slots. This keeps the bracket
structure uniform and closes the "adding a child to a filled parent" gap — there
is no post-entry TP-add path that could create a non-bracket child.
"""

from copy import deepcopy

from domain.types import TargetDict

# Points past entry for placeholder TPs. Far enough that an intraday move
# cannot reach them on MNQ/MES; close enough that "TP at +1000 pts" reads
# as "placeholder" to a human looking at trade logs.
PLACEHOLDER_TP_POINTS: tuple[float, float] = (1000.0, 1500.0)

PLACEHOLDER_ORIGIN = "placeholder"
PLACEHOLDER_LEVEL = "placeholder"


def _is_real_target(t: TargetDict) -> bool:
    """Real TPs have qty > 0 and are not the qty=0 'remainder' slot."""
    return int(t.get("quantity", 0)) > 0 and t.get("level") != "remainder"


def _placeholder_slot(points: float, quantity: int) -> TargetDict:
    return {
        "points": points,
        "quantity": quantity,
        "level": PLACEHOLDER_LEVEL,
        "origin": PLACEHOLDER_ORIGIN,
        "status": "pending",
    }


def pad_targets_with_placeholders(
    targets: list[TargetDict],
    position_qty: int,
) -> list[TargetDict]:
    """
    Ensure exactly 2 real (qty>0) TP targets, padding with placeholders at
    PLACEHOLDER_TP_POINTS where the user/profile provided fewer than 2.

    Args:
        targets: Input target list. May contain 0-2 real targets plus an
                 optional vestigial qty=0 'remainder' sentinel, which is
                 dropped (no IBKR order, no consumer in the native-bracket
                 model — see 83839a2a).
        position_qty: Trade's position quantity.

    Returns:
        New target list with exactly min(2, position_qty) qty>0 entries,
        sorted by points ascending. Any qty=0 'remainder' sentinel in the
        input is dropped. Real targets keep their original origin/level;
        padded slots have origin="placeholder" / level="placeholder".

    Raises:
        ValueError: if > 2 real targets provided, or if partition invariants
                    can't be honored (2 real targets whose qty sum != position_qty).

    Qty split (Option B):
        - position_qty == 1: exactly ONE qty>0 slot (a 1-lot is a single
          native bracket). Keeps the nearest real target (or one placeholder
          at +1000 if none). Output re-pads to itself unchanged.
        - 2 real targets (position_qty >= 2): pass through when sum(qty) ==
          position_qty; otherwise auto-distribute position_qty across the two
          legs (nearer leg gets the ceil).
        - 1 real target (position_qty >= 2):
            * If user_qty < position_qty: real + placeholder at +1500 with
              qty = position_qty - user_qty.
            * If user_qty >= position_qty: shave real down to position_qty - 1,
              placeholder gets qty=1 (partition). Both become real bracket
              children at IBKR; the placeholder at +1500 is unreachable, so
              the partition holds for the lifetime of the trade.
        - 0 real targets (position_qty >= 2): two placeholders at +1000 / +1500,
          split (ceil(pos/2), floor(pos/2)).
    """
    if position_qty < 1:
        raise ValueError(f"position_qty must be >= 1, got {position_qty}")

    real = [deepcopy(t) for t in targets if _is_real_target(t)]

    if len(real) > 2:
        raise ValueError(
            f"At most 2 real TP targets allowed; got {len(real)}. "
            f"Fix profile config or reduce target count."
        )

    # A 1-lot is a single native bracket → exactly ONE qty>0 TP. Returning one
    # slot (not the legacy OCA-era [q1,q1] non-partition pair) keeps pad()
    # idempotent: re-padding its own output is a no-op. The old pair let a
    # limit-price edit on a qty=1 LMT re-pad to [q1,q0] via the 2-real
    # auto-distribute branch and trip the placement invariant. Repro:
    # 2026-06-22 trade 734d9ad1 — qty=1 MNQ short, edit limit → HTTP 500.
    if position_qty == 1:
        if real:
            rt = min(real, key=lambda t: float(t.get("points", 0.0)))
            rt["quantity"] = 1
            return [rt]
        return [_placeholder_slot(PLACEHOLDER_TP_POINTS[0], 1)]

    if len(real) == 2:
        real.sort(key=lambda t: float(t.get("points", 0.0)))
        total = sum(int(t.get("quantity", 0)) for t in real)
        if total != position_qty:
            # Auto-distribute position_qty across the two existing TP legs (nearer
            # leg gets the ceil) instead of rejecting. Lets an N>2 trade — or any
            # position_qty that doesn't match the configured tp1_qty/tp2_qty split
            # — bracket cleanly: the two TP price levels are preserved, only the
            # per-leg quantities are reassigned so they partition position_qty.
            # A split that already partitions position_qty is left untouched above.
            real[0]["quantity"] = (position_qty + 1) // 2
            real[1]["quantity"] = position_qty // 2
        return real

    if len(real) == 1:
        rt = real[0]
        real_qty = int(rt.get("quantity", 0))
        if real_qty >= position_qty:
            # Shave the real TP to position_qty - 1 and let the placeholder
            # hold the remainder. Each becomes its own native bracket; the
            # placeholder at +1500 is far enough that it won't fire under
            # normal market moves, so the partition holds for the trade's
            # lifetime.
            rt["quantity"] = position_qty - 1
            placeholder_qty = 1
        else:
            placeholder_qty = position_qty - real_qty
        placeholder = _placeholder_slot(PLACEHOLDER_TP_POINTS[1], placeholder_qty)
        slots = [rt, placeholder]
        slots.sort(key=lambda t: float(t.get("points", 0.0)))
        return slots

    q1 = (position_qty + 1) // 2
    q2 = position_qty // 2
    return [
        _placeholder_slot(PLACEHOLDER_TP_POINTS[0], q1),
        _placeholder_slot(PLACEHOLDER_TP_POINTS[1], q2),
    ]


def is_placeholder_target(t: TargetDict) -> bool:
    """True if the target is a placeholder (padded) slot."""
    return t.get("origin") == PLACEHOLDER_ORIGIN


def to_manual_target(points: float, quantity: int, level: str) -> TargetDict:
    """Build a manual TargetDict (origin='manual', status='pending')."""
    return {
        "points": points,
        "quantity": quantity,
        "level": level,
        "origin": "manual",
        "status": "pending",
    }


def target_abs_price(t: TargetDict, entry_price: float, is_long: bool) -> float:
    """Resolve a target to an absolute price.

    Uses level_price when set (KL/zone targets); otherwise computes from
    points + entry direction. Used by IBKR bracket placement and by the
    edit endpoint when calling modify_limit_order.
    """
    lp = t.get("level_price")
    if isinstance(lp, (int, float)):
        return float(lp)
    pts = float(t.get("points", 0.0))
    return entry_price + pts if is_long else entry_price - pts


def enforce_bracket_invariant(
    exit_settings: dict[str, object],
    position_qty: int,
) -> dict[str, object]:
    """
    Ensure exit_settings can back a 4-leg IBKR bracket:
      - stop_loss.price is present and > 0
      - targets has exactly 2 qty>0 entries (padded with placeholders if needed)

    Mutates and returns exit_settings. Raises ValueError if stop is missing or
    targets can't be normalized (e.g., > 2 real targets).
    """
    sl = exit_settings.get("stop_loss")
    if not isinstance(sl, dict) or not sl.get("price") or float(sl.get("price", 0)) <= 0:
        raise ValueError(
            "Bracket invariant: stop_loss.price must be set and > 0. "
            "Every trade requires a stop loss."
        )

    targets = exit_settings.get("targets") or []
    if not isinstance(targets, list):
        raise ValueError(f"Bracket invariant: targets must be a list, got {type(targets).__name__}")

    padded = pad_targets_with_placeholders(targets, position_qty)
    exit_settings["targets"] = padded
    return exit_settings
