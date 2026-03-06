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
    PartialExitDict,
    ScaleOutFieldsDict,
    StopLossSettingsDict,
    TradeExitRow,
    TradeRow,
    TradeRowWithContext,
)
from utils.instruments import get_contract_multiplier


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


def format_tags(tags: Any) -> str:
    """
    Convert tags to comma-separated string for frontend compatibility.

    Tags in DB are stored as JSON array strings like '["tag1", "tag2"]'.
    Frontend expects comma-separated strings like 'tag1,tag2'.
    """
    if not tags:
        return ""
    if isinstance(tags, str):
        # Try to parse as JSON array
        try:
            import json

            parsed = json.loads(tags)
            if isinstance(parsed, list):
                return ",".join(str(t) for t in parsed)
        except (json.JSONDecodeError, TypeError):
            pass
        # Already a string, return as-is
        return tags
    if isinstance(tags, list):
        return ",".join(str(t) for t in tags)
    return str(tags)


def get_direction(trade: TradeRow) -> str:
    """Get trade direction from trade record (long/short)."""
    direction = trade.get("direction", "long")
    # Normalize legacy values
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
    return {
        "sequence": exit_row["exit_sequence"],
        "quantity": quantity,
        "exit_price": float(exit_row["exit_price"]),
        "exit_reason": exit_row["exit_reason"],
        "points": pnl_points,
        "pnl_dollars": pnl_points * contract_multiplier * quantity,
        "closed_at": exit_row["closed_at"].isoformat(),
    }


def transform_scale_out_fields(
    trade: TradeRow,
    partial_exits: list[TradeExitRow] | None = None,
) -> ScaleOutFieldsDict:
    """Transform scale-out related fields for API response.

    Pure function: (TradeRow, list[TradeExitRow]) -> ScaleOutFieldsDict
    Works for both open and closed trades.
    """
    from utils.instruments import get_contract_multiplier

    initial_qty = trade.get("initial_quantity") or trade.get("quantity", 1)
    rem = trade.get("remaining_quantity")
    remaining_qty = rem if rem is not None else initial_qty

    result: ScaleOutFieldsDict = {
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
    trade_mode = "live" if is_live else ("sim" if backtest_run_id else "paper")

    return {
        "id": str(trade["id"]),
        "opened_at": trade["opened_at"].isoformat(),
        "ticker": ticker,
        "trading_account": trade["trading_account"],
        "direction": get_direction(trade),
        "entry_price": float(trade["entry_price"]) if trade.get("entry_price") else 0,
        "tighter_stop_triggered": trade.get("tighter_stop_triggered", False),
        "is_live": is_live,
        "trade_mode": trade_mode,
        "tags": format_tags(trade.get("tags")),
        "manual": trade.get("manual", False),
        "qualification_details": _merge_qualification_trace(
            safe_jsonb(trade.get("qualification_details")),
            safe_jsonb(trade.get("qualification_trace")),
        ),
        "alert_source": trade.get("alert_source"),
        "price_source": trade.get("price_source", "live"),
        # Instrument type and contract multiplier (derived from ticker)
        "instrument_type": get_instrument_type(ticker),
        "contract_multiplier": get_contract_multiplier(ticker),
        "quantity": trade.get("quantity", 1),
        "initial_quantity": trade.get("initial_quantity") or trade.get("quantity", 1),
        "backtest_run_id": str(backtest_run_id) if backtest_run_id else None,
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
    - Stop loss: from stop_loss.initial
    - Profit targets: from take_profit.remainder or scale_out.targets (manual edit)
    """
    price_stop_loss = None
    price_profit_target = None
    scale_out_targets = None

    exit_settings = trade.get("exit_settings")
    if exit_settings:
        # Handle JSON string from database
        if isinstance(exit_settings, str):
            import json

            try:
                exit_settings = json.loads(exit_settings)
            except json.JSONDecodeError:
                exit_settings = None

        if exit_settings and isinstance(exit_settings, dict):
            # Extract stop_loss.initial
            sl_dict = cast("StopLossSettingsDict | None", exit_settings.get("stop_loss"))
            stop_loss_pts = (
                safe_float(sl_dict.get("initial")) if isinstance(sl_dict, dict) else None
            )
            if stop_loss_pts is not None:
                entry_price = safe_float(trade.get("entry_price"))
                direction = trade.get("direction", "long")
                if entry_price:
                    is_long = direction in ("long", "bullish")
                    price_stop_loss = (
                        entry_price - stop_loss_pts if is_long else entry_price + stop_loss_pts
                    )

            entry_price = safe_float(trade.get("entry_price"))
            direction = trade.get("direction", "long")
            is_long = direction in ("long", "bullish")

            # Extract profit target from take_profit.remainder
            take_profit = exit_settings.get("take_profit")
            if take_profit and isinstance(take_profit, dict):
                remainder = take_profit.get("remainder")
                if remainder and isinstance(remainder, dict) and remainder.get("enabled"):
                    points = safe_float(remainder.get("points"))
                    if points and entry_price:
                        price_profit_target = (
                            entry_price + points if is_long else entry_price - points
                        )

                # Extract resolved key level TP target
                kl = take_profit.get("key_level")
                if kl and isinstance(kl, dict) and "target_points" in kl:
                    kl_points = safe_float(kl.get("target_points"))
                    kl_qty_raw = kl.get("quantity", 1)
                    kl_qty = int(kl_qty_raw) if isinstance(kl_qty_raw, (int, float)) else 1
                    kl_price = safe_float(kl.get("target_price"))
                    if kl_qty > 0 and kl_points and kl_price:
                        scale_out_targets = [
                            {
                                "points": kl_points,
                                "quantity": kl_qty,
                                "price": round(kl_price, 2),
                                "level_name": kl.get("level_name"),
                            }
                        ]
                        if price_profit_target is None:
                            price_profit_target = round(kl_price, 2)

            # Extract profit targets from scale_out.targets (manual price target edit)
            scale_out = exit_settings.get("scale_out")
            if scale_out and isinstance(scale_out, dict) and scale_out.get("enabled"):
                targets = scale_out.get("targets", [])
                if targets and isinstance(targets, list):
                    scale_out_targets = []
                    for target in targets:
                        if isinstance(target, dict):
                            points = safe_float(target.get("points"))
                            qty_raw = target.get("quantity", 0)
                            qty = int(qty_raw) if isinstance(qty_raw, (int, float)) else 0
                            if qty > 0 and points and entry_price:
                                price = entry_price + points if is_long else entry_price - points
                                t: dict[str, Any] = {
                                    "points": points,
                                    "quantity": qty,
                                    "price": round(price, 2),
                                }
                                if target.get("manual"):
                                    t["manual"] = True
                                scale_out_targets.append(t)

                    if scale_out_targets:
                        price_profit_target = safe_float(scale_out_targets[0]["price"])

    return {
        "profit_target": None,  # Legacy field removed
        "stop_loss": None,  # Legacy field removed
        "price_profit_target": price_profit_target,
        "price_stop_loss": price_stop_loss,
        "scale_out_targets": scale_out_targets,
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


def transform_pnl_from_trade(
    trade: TradeRow, exits: list[TradeExitRow] | None = None
) -> dict[str, Any]:
    """Transform P&L fields from stored trade values (for closed trades).

    pnl_points is stored in DB. pnl_dollars and pnl_pct are derived at read time.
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
        exits: Optional list of exit records for scale-out trades.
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

    # Derive pnl_pct and pnl_dollars from stored pnl_points
    pnl_pts = float(trade.get("pnl_points") or 0)
    entry_price = float(trade.get("entry_price") or 0)
    result["pnl_pct"] = round(derive_pnl_pct(pnl_pts, entry_price), 2)
    result["pnl_dollars"] = round(get_trade_pnl_dollars(trade), 2)
    result["peak_pnl_pts"] = round(peak_pnl_pts, 2)
    result["peak_pnl_dollars"] = round(peak_pnl_dollars, 2)
    result["max_drawdown_pts"] = round(max_drawdown_pts, 2)
    result["max_drawdown_dollars"] = round(max_drawdown_dollars, 2)

    return result


def transform_pending_trade(trade: TradeRow) -> dict[str, Any]:
    """
    Transform a pending trade record to API response format.

    Converts Decimal fields to float to prevent JSON serialization issues.
    Used for /trades/pending endpoint.

    Must match PendingTradeItem schema in schemas/responses.py.
    """
    ticker = trade.get("ticker")
    if not ticker:
        raise ValueError(f"Pending trade {trade.get('id')} missing required 'ticker' field")
    return {
        "id": str(trade["id"]),
        "ticker": ticker,
        "direction": get_direction(trade),
        "status": trade.get("status", "pending"),
        "quantity": trade.get("quantity", 1),
        "initial_quantity": trade.get("initial_quantity") or trade.get("quantity", 1),
        # Price fields - convert Decimal to float
        "limit_price": safe_float(trade.get("limit_price")),
        "price_profit_target": safe_float(trade.get("price_profit_target")),
        "price_stop_loss": safe_float(trade.get("price_stop_loss")),
        "opened_at": trade["opened_at"].isoformat() if trade.get("opened_at") else None,
        # Cancellation reason derived from status (None for active pending orders)
        "exit_reason": trade["status"]
        if trade["status"] in ("cancelled", "expired", "invalidated")
        else None,
        # Exit settings for scale-out targets display
        "exit_settings": safe_jsonb(trade.get("exit_settings")),
    }


def transform_open_trade(trade: TradeRowWithContext) -> dict[str, Any]:
    """
    Transform an open trade record for API response.

    Handles JSONB fields that asyncpg returns as strings:
    - config_snapshot
    - qualification_details
    - exit_settings
    """
    result = dict(trade)

    # Convert JSONB string fields to dicts
    result["config_snapshot"] = safe_jsonb(trade.get("config_snapshot"))
    result["qualification_details"] = safe_jsonb(trade.get("qualification_details"))
    result["exit_settings"] = safe_jsonb(trade.get("exit_settings"))

    return result
