"""
Trade transformation utilities.

Transforms database trade records to API response format with consistent
field handling and null-safe conversions.
"""

import json
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Optional, cast
from uuid import UUID

from domain.types import (
    BracketRow,
    PartialExitDict,
    PartialExitFieldsDict,
    StopLossSettingsDict,
    TradeExitRow,
    TradeRow,
    TradeRowWithContext,
)
from utils.instruments import get_contract_multiplier

# Stop-management trigger labels surfaced on the trade card's
# `position.stop.tightening_reason`. Must mirror the TypeScript union in
# `apps/web/src/types/position.ts`.
_TIGHTENING_REASONS: frozenset[str] = frozenset(
    {"tighten_on_tp", "tighten_on_in_profit", "stale_trade_be"}
)

# IBKR order statuses considered "terminal" for target/stop display.
_IBKR_FILLED: frozenset[str] = frozenset({"Filled"})
_IBKR_CANCELLED: frozenset[str] = frozenset({"Cancelled", "ApiCancelled", "Inactive"})


def _resolve_target_status(broker_status: object, target: dict[str, Any]) -> str:
    """Map IBKR broker status → trade-card target status.

    Broker truth wins when present: a Cancelled bracket child can't fill,
    so the card shouldn't list it as "pending." Falls back to the JSONB
    intent for trades without IBKR linkage (backtest / pre-broker-ack).
    """
    if isinstance(broker_status, str):
        if broker_status in _IBKR_FILLED:
            return "filled"
        if broker_status in _IBKR_CANCELLED:
            return "cancelled"
        return "pending"
    return str(target.get("status", "pending"))


def serialize_for_json(obj: Any) -> Any:
    """
    Recursively convert an object to JSON-serializable types.

    Handles:
    - UUID -> str
    - Decimal -> float
    - datetime/date -> ISO string
    - dict -> recursively serialize values
    - list -> recursively serialize items
    - asyncpg.Record -> dict (then recursively serialize)
    - TimeContext -> exclude bulky data fields (prices, levels, zones, market_conditions)

    Use this when passing data to EventBus or WebSocket that may contain
    database types like UUID, Decimal, or datetime.
    """
    if obj is None:
        return None
    if isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, UUID):
        return str(obj)
    if isinstance(obj, Decimal):
        return float(obj)
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, date):
        return obj.isoformat()

    # Handle TimeContext specially - exclude bulky data fields
    if hasattr(obj, "__class__") and obj.__class__.__name__ == "TimeContext":
        return {
            "ticker": getattr(obj, "ticker", None),
            "current_time": serialize_for_json(getattr(obj, "current_time", None)),
        }

    if isinstance(obj, dict):
        return {k: serialize_for_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [serialize_for_json(item) for item in obj]
    # Handle asyncpg.Record and similar dict-like objects
    if hasattr(obj, "keys") and callable(obj.keys):
        return {k: serialize_for_json(obj[k]) for k in obj.keys()}
    # Fallback: try str()
    return str(obj)


def safe_jsonb(value: Any) -> Optional[dict[str, Any]]:
    """
    Safely parse JSONB value from database.

    asyncpg returns JSONB as strings by default (without codec registration).
    This helper handles both string and dict inputs.
    """
    if value is None:
        return None
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            result = json.loads(value)
            return result if isinstance(result, dict) else None
        except (json.JSONDecodeError, TypeError):
            return None
    return None


def safe_float(value: Any) -> Optional[float]:
    """Safely convert to float, returning None if not possible."""
    if value is None:
        return None
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def safe_int(value: Any) -> Optional[int]:
    """Safely convert to int, returning None if not possible."""
    if value is None:
        return None
    try:
        return int(value)
    except (ValueError, TypeError):
        return None


def safe_round(value: Any, decimals: int = 0) -> Optional[float]:
    """Safely round a value, returning None if not possible."""
    if value is None:
        return None
    try:
        return round(float(value), decimals) if decimals else round(float(value))
    except (ValueError, TypeError):
        return None


def get_direction(trade: TradeRow) -> str:
    """Get trade direction from trade record (long/short)."""
    direction = trade.get("direction", "long")
    if direction == "bullish":
        return "long"
    elif direction == "bearish":
        return "short"
    return direction


def transform_partial_exit(exit_row: TradeExitRow, contract_multiplier: int = 1) -> PartialExitDict:
    """Transform a trade_exits row to API response format.

    Pure function: TradeExitRow -> PartialExitDict
    pnl_dollars is computed from pnl_points * contract_multiplier * quantity.
    """
    pnl_points = float(exit_row["pnl_points"])
    quantity = exit_row["quantity"]
    result: PartialExitDict = {
        "sequence": exit_row["exit_sequence"],
        "quantity": quantity,
        "exit_price": float(exit_row["exit_price"]),
        "exit_reason": exit_row["exit_reason"],
        "points": pnl_points,
        "pnl_dollars": pnl_points * contract_multiplier * quantity,
        "closed_at": exit_row["closed_at"].isoformat(),
    }
    level_tvid = exit_row.get("level_tvid")
    if level_tvid:
        result["level_tvid"] = level_tvid
    closed_by_ref = exit_row.get("closed_by_ref")
    if closed_by_ref:
        result["closed_by_ref"] = closed_by_ref
    return result


def transform_partial_exit_fields(
    trade: TradeRow,
    partial_exits: list[TradeExitRow] | None = None,
) -> PartialExitFieldsDict:
    """Transform partial exit fields for API response.

    Pure function: (TradeRow, list[TradeExitRow]) -> PartialExitFieldsDict
    Works for both open and closed trades.
    """
    from utils.instruments import get_contract_multiplier

    initial_qty = trade.get("initial_quantity") or 1
    rem = trade.get("remaining_quantity")
    remaining_qty = rem if rem is not None else initial_qty

    result: PartialExitFieldsDict = {
        "initial_quantity": initial_qty,
        "remaining_quantity": remaining_qty,
    }

    if partial_exits:
        ticker = trade.get("ticker", "")
        multiplier = get_contract_multiplier(ticker) if ticker else 1
        transformed = [transform_partial_exit(e, multiplier) for e in partial_exits]
        result["partial_exits"] = transformed
        result["realized_pnl_dollars"] = sum(e["pnl_dollars"] for e in transformed)

    return result


def _merge_qualification_trace(
    details: Optional[dict[str, Any]],
    trace: Optional[dict[str, Any]],
) -> Optional[dict[str, Any]]:
    """Merge qualification_trace (separate DB column) into qualification_details."""
    if not trace:
        return details
    if details:
        details["qualification_trace"] = trace
        return details
    return {"qualification_trace": trace}


def transform_base_trade_fields(trade: TradeRowWithContext) -> dict[str, Any]:
    """
    Transform common trade fields shared by all endpoints.

    Returns base fields that appear in open, closed, and history responses.
    """
    from utils.instruments import get_instrument_type

    ticker = trade.get("ticker")
    if not ticker:
        raise ValueError(f"Trade {trade.get('id')} missing required 'ticker' field")

    backtest_run_id = trade.get("backtest_run_id")
    trading_account = trade.get("trading_account", "")
    is_live = trading_account == "Live"
    trade_mode: str = "live" if is_live else ("sim" if backtest_run_id else "paper")

    initial_qty = trade.get("initial_quantity") or 1
    return {
        "id": str(trade["id"]),
        "opened_at": trade["opened_at"].isoformat(),
        "ticker": ticker,
        "trading_account": trade["trading_account"],
        "direction": get_direction(trade),
        "entry_price": float(trade["entry_price"]) if trade.get("entry_price") else 0,
        "trade_mode": trade_mode,
        "manual": trade.get("manual", False),
        "qualification_details": _merge_qualification_trace(
            safe_jsonb(trade.get("qualification_details")),
            safe_jsonb(trade.get("qualification_trace")),
        ),
        "trade_alert": {
            "source": trade.get("alert_source"),
            "tvid": trade.get("alert_tvid") or "000000",
            "zone_tvid": trade.get("zone_tvid"),
            "tv_alert_message": trade.get("tv_alert_message"),
        },
        # Instrument type and contract multiplier (derived from ticker)
        "instrument_type": get_instrument_type(ticker),
        "contract_multiplier": get_contract_multiplier(ticker),
        "initial_quantity": initial_qty,
        "backtest_run_id": str(backtest_run_id) if backtest_run_id else None,
        "contract_ticker": trade.get("contract_ticker"),
    }


def transform_exit_fields(
    trade: TradeRow, exits: list[TradeExitRow] | None = None
) -> dict[str, Any]:
    """Transform exit-related fields for closed trades.

    Derives exit_reason from the last exit record (by sequence) when exits
    are provided, falling back to injected exit_reason on the trade dict
    (set by trade_service.close_trade for downstream consumers).
    """
    closed_at = trade.get("closed_at")

    # Derive exit_reason from exits (last exit by sequence)
    exit_reason: str = ""
    if exits:
        exit_reason = exits[-1]["exit_reason"]
    elif trade.get("exit_reason"):
        # exit_reason is injected into the trade dict by trade_service.close_trade()
        # (not part of TradeRow TypedDict since column was dropped)
        exit_reason = str(trade.get("exit_reason"))

    return {
        "closed_at": closed_at.isoformat() if closed_at else None,
        "exit_price": safe_float(trade.get("exit_price")),
        "exit_reason": exit_reason,
    }


def transform_target_fields(trade: TradeRow) -> dict[str, Any]:
    """Transform profit target and stop loss fields.

    Extracts stop/target from exit_settings JSONB column.
    - Stop loss: nested as stop.{price, level, tvid, updated_at}
    - Profit targets: from exit_settings.targets[] with nested level
    """
    stop: dict[str, Any] | None = None
    price_profit_target = None
    targets = None

    exit_settings = trade.get("exit_settings")
    if exit_settings:
        if isinstance(exit_settings, str):
            try:
                exit_settings = json.loads(exit_settings)
            except json.JSONDecodeError:
                exit_settings = None

        if exit_settings and isinstance(exit_settings, dict):
            # Extract stop loss — nested object
            sl_dict = cast("StopLossSettingsDict | None", exit_settings.get("stop_loss"))
            if isinstance(sl_dict, dict):
                # Prefer the broker mirror (joined in as ``sl_broker_aux_price``,
                # COALESCEd against keryx intent). exit_settings is the
                # at-creation template — used only as a last-resort fallback
                # for legacy rows that have no intent or broker leg.
                sl_broker = trade.get("sl_broker_aux_price")
                sl_price = safe_float(sl_broker) if sl_broker is not None else None
                if sl_price is None:
                    sl_price = safe_float(sl_dict.get("price"))
                sl_exit_reason = trade.get("sl_exit_reason")
                tightening_reason = (
                    sl_exit_reason if sl_exit_reason in _TIGHTENING_REASONS else None
                )
                stop = {
                    "price": sl_price,
                    "level": sl_dict.get("level"),
                    "tvid": sl_dict.get("tvid"),
                    "updated_at": sl_dict.get("level_updated_at"),
                    "from_ibkr": bool(trade.get("sl_from_ibkr")),
                    "tightening_reason": tightening_reason,
                }

            entry_price = safe_float(trade.get("entry_price"))
            direction = trade.get("direction", "long")
            is_long = direction in ("long", "bullish")

            # Broker mirror prices indexed by tp_rank (1-based). Slot 0 is
            # tp_rank=1, slot 1 is tp_rank=2. `target.level` carries the
            # structural name (e.g. "POC", "fallback", "remainder") — never
            # "tp1"/"tp2" — so the only safe broker overlay key is array
            # position. This matches BracketController's tp_rank = i+1
            # assignment from the same JSONB list.
            tp_broker_by_rank: list[Any] = [
                trade.get("tp1_broker_price"),
                trade.get("tp2_broker_price"),
            ]
            tp_from_ibkr_by_rank: list[bool] = [
                bool(trade.get("tp1_from_ibkr")),
                bool(trade.get("tp2_from_ibkr")),
            ]
            tp_broker_status_by_rank: list[Any] = [
                trade.get("tp1_broker_status"),
                trade.get("tp2_broker_status"),
            ]

            # Extract targets from unified targets[] list
            targets_list = exit_settings.get("targets")
            if targets_list and isinstance(targets_list, list) and entry_price:
                targets = []
                for i, target in enumerate(targets_list):
                    if not isinstance(target, dict):
                        continue
                    points = safe_float(target.get("points"))
                    qty_raw = target.get("quantity", 0)
                    qty = int(qty_raw) if isinstance(qty_raw, (int, float)) else 0
                    if points:
                        # The 'remainder' slot is a display-only synthetic
                        # target with no bracket and no broker order.
                        is_remainder = target.get("level") == "remainder"
                        has_broker_slot = not is_remainder and i < len(tp_broker_by_rank)
                        broker_price = safe_float(tp_broker_by_rank[i]) if has_broker_slot else None
                        from_ibkr = tp_from_ibkr_by_rank[i] if has_broker_slot else False
                        broker_status = tp_broker_status_by_rank[i] if has_broker_slot else None
                        if broker_price is not None:
                            price = broker_price
                            # Recompute points from the broker price so
                            # the displayed (price, points) pair stays
                            # consistent when an operator edits the TP
                            # via IBKR mobile. The placeholder target's
                            # stored points (e.g. 1500 for the
                            # "never-trigger" sentinel) is meaningless
                            # once the broker carries a real edited price.
                            # Repro: 2026-05-27 trade bf2452b0 TP2 — broker
                            # at $29940 with placeholder points=1500
                            # rendered as "+1500 pts at $29940" instead
                            # of the actual +65 pts the operator wanted.
                            points = (
                                broker_price - entry_price
                                if is_long
                                else entry_price - broker_price
                            )
                        else:
                            price = entry_price + points if is_long else entry_price - points
                        level: dict[str, Any] = {
                            "name": target.get("level", "custom"),
                        }
                        if target.get("tvid"):
                            level["tvid"] = target["tvid"]
                        if target.get("level_updated_at"):
                            level["updated_at"] = target["level_updated_at"]
                        t: dict[str, Any] = {
                            "points": points,
                            "quantity": qty,
                            "price": round(price, 2),
                            "level": level,
                            "origin": target.get("origin", "auto"),
                            "status": _resolve_target_status(broker_status, target),
                            "from_ibkr": from_ibkr,
                        }
                        targets.append(t)

                if targets:
                    price_profit_target = safe_float(targets[0]["price"])

    return {
        "price_profit_target": price_profit_target,
        "stop": stop,
        "targets": targets,
    }


def compute_points(entry_price: float, compare_price: float, direction: str) -> float:
    """Calculate points change for a position.

    Args:
        entry_price: Entry price of the trade
        compare_price: Current price (open) or exit price (closed)
        direction: 'long', 'short', 'bullish', or 'bearish'

    Returns:
        Points change (positive = profit, negative = loss)
    """
    points = compare_price - entry_price
    if direction in ("short", "bearish"):
        points = -points
    return round(points, 2)


def transform_brackets(
    brackets: list[BracketRow],
    derived_states: dict[UUID, str] | None = None,
) -> list[dict[str, Any]]:
    """Serialize keryx_brackets rows for the trade-card sub-bracket display.

    One row per IBKR native bracket (parent + SL + TP). The frontend joins
    tp_rank back to the trade's targets[] for the TP price and reads
    stop.price for the SL price. Per-bracket lifecycle status is not stored —
    it's derived from keryx_orders + ibkr_orders (BracketStateDerivation) and
    passed in via `derived_states` (keyed by bracket id). Callers that can't
    derive (no broker engine) omit it; the frontend then falls back to
    'pending'.
    """
    states = derived_states or {}
    return [
        {
            "id": str(b["id"]),
            "tp_rank": b.get("tp_rank", 1),
            "quantity": b.get("quantity", 0),
            "ibkr_entry_order_id": b.get("ibkr_entry_order_id"),
            "ibkr_stop_order_id": b.get("ibkr_stop_order_id"),
            "ibkr_tp_order_id": b.get("ibkr_tp_order_id"),
            "derived_state": states.get(b["id"]),
        }
        for b in brackets
    ]


def transform_pnl_from_trade(
    trade: TradeRow, exits: list[TradeExitRow] | None = None
) -> dict[str, Any]:
    """Transform P&L fields from stored trade values (for closed trades).

    `get_trade_pnl_dollars` prefers broker truth
    (`ibkr_executions.realized_pnl` summed via the `ibkr_truth` LATERAL
    in `_TRADE_SELECT`) when present; falls back to
    `pnl_points × multiplier × qty` for backtest / manual / pre-
    CommissionReport trades.
    """
    from utils.instruments import derive_pnl_pct, get_trade_pnl_dollars

    points = float(trade.get("pnl_points") or 0)
    pnl_dollars = get_trade_pnl_dollars(trade)
    entry_price = float(trade.get("entry_price") or 0)
    pnl_pct = round(derive_pnl_pct(points, entry_price), 2)

    return {
        "points": round(points, 2),
        "pnl_pct": pnl_pct,
        "pnl_dollars": round(pnl_dollars, 2),
        "peak_pnl_pts": safe_round(trade.get("peak_pnl_pts"), 2) or 0,
        "max_drawdown_pts": safe_round(trade.get("max_drawdown_pts"), 2) or 0,
    }


def transform_closed_position(
    trade: TradeRowWithContext, exits: list[TradeExitRow] | None = None
) -> dict[str, Any]:
    """
    Transform a closed trade record to API response format.

    Use for /positions/closed endpoint.

    Args:
        trade: Trade record from database
        exits: Optional list of exit records for trades with partial exits.
               When provided, points are summed from all exits.
    """
    result = transform_base_trade_fields(trade)
    result.update(transform_exit_fields(trade, exits))
    result.update(transform_pnl_from_trade(trade, exits))
    result.update(transform_target_fields(trade))
    return result


def transform_history_position(
    trade: TradeRowWithContext,
    peak_pnl_pts: float,
    peak_pnl_dollars: float,
    max_drawdown_pts: float,
    max_drawdown_dollars: float,
) -> dict[str, Any]:
    """
    Transform a historical trade record to API response format.

    Use for /positions/history endpoint.

    Args:
        trade: Trade record from database
        peak_pnl_pts: Peak P&L in points
        peak_pnl_dollars: Peak P&L in dollars
        max_drawdown_pts: Max drawdown in points
        max_drawdown_dollars: Max drawdown in dollars
    """
    from utils.instruments import derive_pnl_pct, get_trade_pnl_dollars

    result = transform_base_trade_fields(trade)
    result.update(transform_exit_fields(trade))

    pnl_pts = float(trade.get("pnl_points") or 0)
    entry_price = float(trade.get("entry_price") or 0)
    result["pnl_pct"] = round(derive_pnl_pct(pnl_pts, entry_price), 2)
    result["pnl_dollars"] = round(get_trade_pnl_dollars(trade), 2)
    result["peak_pnl_pts"] = round(peak_pnl_pts, 2)
    result["peak_pnl_dollars"] = round(peak_pnl_dollars, 2)
    result["max_drawdown_pts"] = round(max_drawdown_pts, 2)
    result["max_drawdown_dollars"] = round(max_drawdown_dollars, 2)

    return result


def transform_pending_trade(trade: TradeRowWithContext) -> dict[str, Any]:
    """
    Transform a pending trade record to Position-shaped API response.

    Reuses transform_base_trade_fields + transform_target_fields so pending
    orders share the same data shape as open/closed trades, with pending-specific
    fields (limit_price, exit_reason) added on top.

    limit_price is sourced from keryx_orders.intended_price for the
    entry leg; repository queries that produce pending-shaped rows must
    JOIN that table and surface it as a `limit_price` key.
    """
    position = transform_base_trade_fields(trade)
    position.update(transform_target_fields(trade))

    # Pending-specific fields
    position["status"] = trade.get("status", "pending")
    # pending_approval has no keryx_orders row yet — the proposed limit price
    # lives on entry_price until the operator approves and we write
    # keryx_orders.intended_price.
    limit_price = trade.get("limit_price")
    if limit_price is None and trade.get("status") == "pending_approval":
        limit_price = trade.get("entry_price")
    position["limit_price"] = safe_float(limit_price)
    position["limit_price_from_ibkr"] = bool(trade.get("limit_price_from_ibkr"))
    position["exit_reason"] = trade["status"] if trade["status"] == "cancelled" else None

    # Zero out P&L fields (no price action yet)
    position["current_price"] = None
    position["points"] = 0
    position["pnl_pct"] = 0
    position["pnl_dollars"] = 0
    position["peak_pnl_pts"] = 0
    position["peak_pnl_dollars"] = 0
    position["max_drawdown_pts"] = 0
    position["max_drawdown_dollars"] = 0

    return position


def transform_open_trade(trade: TradeRowWithContext) -> dict[str, Any]:
    """
    Transform an open trade record for API response.

    Handles JSONB fields that asyncpg returns as strings:
    - qualification_details
    - exit_settings
    """
    result = dict(trade)

    result["qualification_details"] = safe_jsonb(trade.get("qualification_details"))
    result["exit_settings"] = safe_jsonb(trade.get("exit_settings"))

    return result
