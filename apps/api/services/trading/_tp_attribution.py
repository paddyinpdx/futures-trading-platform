"""
Fill-time TP level re-attribution.

Bracket-child TP labels are set at bracket creation from Keryx's intent
(``keryx_orders.exit_reason = "tp:<level>"``). If the operator modifies the
TP at IBKR — e.g. pulls TP1 from $29076.75 (Settlement) down to $29089
(D8EMA) — the label doesn't move with the price. The original-intent label
flows through to ``trade_exits.exit_reason`` and the trade card.

The fix: at TP-fill time, query the ``levels`` table for the trade's
ticker + trading date, find the nearest structural level to the actual fill
price, and override the label. The result follows one of:

    tp:<level_name> (<signed offset>)   when the nearest level is within
                                        the per-instrument buffer
    tp:custom (<signed offset>)         when the nearest level exceeds the
                                        buffer (offset still annotates how
                                        far from the nearest level)
    tp:custom                           when no levels exist for the ticker
                                        + date (rare; backfill gap)

**Exemption — fixed-point TPs are never re-attributed.** ``tp:fixed_tp1`` /
``tp:fixed_tp2`` / ``tp:remainder`` are point-distance targets with no
structural meaning, so the nearest-level offset is misleading noise — a
clean +100pt fill would read as ``tp:custom (-38.50)`` (the distance to some
unrelated level). The operator can't drag these to a different *level* at
IBKR — they only move in points — so the staleness this module fixes can't
arise. Their placement intent label flows through unchanged (the card
renders ``tp:fixed_tp1`` as "Fixed TP"). See prod trade cc593d7c
(2026-06-04).

Per the IBKR-truth read-model design, this is TP-only — SL fills carry
management-state labels (``stop_loss`` / ``tighten_on_tp`` etc.) that are
not level-relative. Path-3 / Path-4 / Path-5 reasons are untouched.

See plans/ibkr-truth-read-model.md §B3.5 for the original triage.
"""

from datetime import date

from domain.types import LevelLookupDict
from repositories.levels import LevelRepository

from ._level_tiers import level_match_buffer_for_ticker

# Fixed-point / non-structural TP intent labels exempt from fill-time
# re-attribution (see module docstring).
_FIXED_TP_LABELS = frozenset({"tp:fixed_tp1", "tp:fixed_tp2", "tp:remainder"})


def _format(level_name: str, offset: float | None) -> str:
    """Render the ``tp:<level> (<signed offset>)`` string.

    offset=None drops the parenthesised suffix (used only when no levels
    exist for the ticker + date).
    """
    if offset is None:
        return f"tp:{level_name}"
    sign = "+" if offset >= 0 else "-"
    return f"tp:{level_name} ({sign}{abs(offset):.2f})"


async def resolve_tp_fill_label(
    levels_repo: LevelRepository,
    ticker: str,
    trading_date: date,
    fill_price: float,
    *,
    intent_label: str | None = None,
) -> str:
    """Return the fill-time TP label for ``trade_exits.exit_reason``.

    For level-anchored TPs, returns a level-relative string — never
    ``"unknown"``. The closed leg's audit trail always carries an offset to
    *some* reference, even if that reference is "no level within instrument
    tolerance."

    ``intent_label`` is the placement label from ``keryx_orders.exit_reason``.
    Fixed-point TPs (see ``_FIXED_TP_LABELS``) are returned unchanged — they
    carry no structural meaning, so re-attribution would mislabel them.
    """
    if intent_label in _FIXED_TP_LABELS:
        return intent_label

    levels: dict[str, LevelLookupDict] = await levels_repo.get_levels_for_date(ticker, trading_date)
    if not levels:
        return _format("custom", None)

    nearest_name: str | None = None
    nearest_price: float | None = None
    nearest_dist = float("inf")
    for name, entry in levels.items():
        price = entry["price"]
        dist = abs(fill_price - price)
        if dist < nearest_dist:
            nearest_dist = dist
            nearest_name = name
            nearest_price = price

    if nearest_name is None or nearest_price is None:
        return _format("custom", None)

    offset = fill_price - nearest_price
    buffer = level_match_buffer_for_ticker(ticker)
    if nearest_dist <= buffer:
        return _format(nearest_name, offset)
    return _format("custom", offset)
