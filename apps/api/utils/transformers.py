"""
Trade transformation utilities.

Transforms database trade records to API response format with consistent
field handling and null-safe conversions.
"""

import json
from typing import Any, Optional


def safe_jsonb(value: Any) -> Optional[dict]:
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
            return json.loads(value)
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


def get_direction(trade: dict) -> str:
    """Get trade direction, deriving from option_type if not present."""
    if trade.get("direction"):
        return trade["direction"]
    return "bullish" if trade.get("option_type") == "call" else "bearish"


def transform_base_trade_fields(trade: dict) -> dict:
    """
    Transform common trade fields shared by all endpoints.

    Returns base fields that appear in open, closed, and history responses.
    Handles both options (with strike, option_type) and futures (without).
    """
    instrument_type = trade.get("instrument_type", "option")

    return {
        "id": str(trade["id"]),
        "opened_at": trade["opened_at"].isoformat(),
        "ticker": trade.get("ticker", "SPX"),
        "trading_account": trade["trading_account"],
        "direction": get_direction(trade),
        # Option-specific fields (None for futures)
        "option_type": trade.get("option_type"),
        "strike": safe_float(trade.get("strike")),
        "entry_price": float(trade["entry_price"]),
        # Greeks (None for futures/stocks)
        "entry_delta": safe_float(trade.get("entry_delta")),
        "entry_iv": safe_float(trade.get("entry_iv")),
        "entry_gamma": safe_float(trade.get("entry_gamma")),
        "breakeven_triggered": trade.get("breakeven_triggered", False),
        "management_mode": trade.get("management_mode"),
        "is_live": trade.get("live", False),
        "tags": format_tags(trade.get("tags")),
        "manual": trade.get("manual", False),
        "raw_confidence": safe_int(trade.get("raw_score")),
        "qualified_confidence": safe_int(trade.get("qualified_score")),
        "qualification_details": safe_jsonb(trade.get("qualification_details")),
        "price_source": trade.get("price_source", "live"),
        # Instrument type and contract multiplier (for futures P&L)
        "instrument_type": instrument_type,
        "contract_multiplier": trade.get("contract_multiplier", 100),
        # Quote source metadata (JSONB from database)
        "entry_quote_source": safe_jsonb(trade.get("entry_quote_source")),
    }


def transform_exit_fields(trade: dict) -> dict:
    """Transform exit-related fields for closed trades."""
    return {
        "closed_at": trade["closed_at"].isoformat() if trade.get("closed_at") else None,
        "exit_price": safe_float(trade.get("exit_price")),
        "exit_option_price": safe_float(trade.get("exit_option_price")),
        "exit_iv": safe_float(trade.get("exit_iv")),
        "exit_gamma": safe_float(trade.get("exit_gamma")),
        "exit_reason": trade.get("exit_reason", ""),
        # Quote source metadata (JSONB from database)
        "exit_quote_source": safe_jsonb(trade.get("exit_quote_source")),
    }


def transform_target_fields(trade: dict) -> dict:
    """Transform profit target and stop loss fields."""
    return {
        "profit_target": safe_float(trade.get("profit_target_pct")),
        "stop_loss": safe_float(trade.get("stop_loss_pct")),
        "target_mode": trade.get("target_mode", "option_pct"),
        "spx_profit_target": safe_float(trade.get("spx_profit_target")),
        "spx_stop_loss": safe_float(trade.get("spx_stop_loss")),
        "breakeven_mode": trade.get("breakeven_mode", "option_pct"),
        "spx_breakeven_price": safe_float(trade.get("spx_breakeven_price")),
    }


def transform_option_price_targets(trade: dict) -> dict:
    """Transform option price stop/target fields (closed positions only)."""
    return {
        "stop_loss_option_price": safe_float(trade.get("stop_loss_option_price")),
        "profit_target_option_price": safe_float(trade.get("profit_target_option_price")),
    }


def transform_pnl_from_trade(trade: dict) -> dict:
    """Transform P&L fields from stored trade values (for closed trades).

    Uses 2 decimal places for pnl_pct to accurately represent small percentage
    changes for futures trades (e.g., 0.08% on a 5-point move).
    """
    return {
        "pnl_pct": safe_round(trade.get("pnl_pct"), 2) or 0,
        "pnl_dollars": safe_round(trade.get("pnl_dollars"), 2) or 0,
        "peak_pnl_pct": safe_round(trade.get("peak_pnl_pct"), 2) or 0,
        "max_drawdown_pct": safe_round(trade.get("max_drawdown_pct"), 2) or 0,
    }


def transform_closed_position(trade: dict) -> dict:
    """
    Transform a closed trade record to API response format.

    Use for /positions/closed endpoint.
    Handles both options (with entry_option_price) and futures (without).
    """
    result = transform_base_trade_fields(trade)
    # entry_option_price is None for futures
    result["entry_option_price"] = safe_float(trade.get("entry_option_price"))
    result.update(transform_exit_fields(trade))
    result.update(transform_pnl_from_trade(trade))
    result.update(transform_target_fields(trade))
    result.update(transform_option_price_targets(trade))
    return result


def transform_history_position(
    trade: dict,
    peak_pnl_pct: float,
    peak_pnl_dollars: float,
    max_drawdown_pct: float,
    max_drawdown_dollars: float,
) -> dict:
    """
    Transform a historical trade record to API response format.

    Use for /positions/history endpoint.
    Handles both options (with entry_option_price) and futures (without).

    Args:
        trade: Trade record from database
        peak_pnl_pct: Calculated peak P&L percentage
        peak_pnl_dollars: Calculated peak P&L in dollars
        max_drawdown_pct: Calculated max drawdown percentage
        max_drawdown_dollars: Calculated max drawdown in dollars
    """
    result = transform_base_trade_fields(trade)
    # entry_option_price is None for futures
    result["entry_option_price"] = safe_float(trade.get("entry_option_price"))
    result.update(transform_exit_fields(trade))

    # Use calculated P&L values (2 decimal places for futures accuracy)
    result["pnl_pct"] = safe_round(trade.get("pnl_pct"), 2) or 0
    result["pnl_dollars"] = safe_round(trade.get("pnl_dollars"), 2) or 0
    result["peak_pnl_pct"] = round(peak_pnl_pct, 2)
    result["peak_pnl_dollars"] = round(peak_pnl_dollars, 2)
    result["max_drawdown_pct"] = round(max_drawdown_pct, 2)
    result["max_drawdown_dollars"] = round(max_drawdown_dollars, 2)

    return result


def transform_pending_trade(trade: dict) -> dict:
    """
    Transform a pending trade record to API response format.

    Converts Decimal fields to float to prevent JSON serialization issues.
    Used for /trades/pending endpoint.
    """
    return {
        "id": str(trade["id"]),
        "opened_at": trade["opened_at"].isoformat(),
        "ticker": trade.get("ticker", "SPX"),
        "direction": get_direction(trade),
        "option_type": trade.get("option_type"),
        "trading_account": trade["trading_account"],
        "status": trade.get("status", "pending"),
        # Price fields - convert Decimal to float
        "limit_price": safe_float(trade.get("limit_price")),
        "entry_price": safe_float(trade.get("entry_price")),
        "entry_price_mode": trade.get("entry_price_mode", "limit_spx"),
        # Target/stop fields
        "target_mode": trade.get("target_mode"),
        "spx_profit_target": safe_float(trade.get("spx_profit_target")),
        "spx_stop_loss": safe_float(trade.get("spx_stop_loss")),
        "breakeven_mode": trade.get("breakeven_mode"),
        "spx_breakeven_price": safe_float(trade.get("spx_breakeven_price")),
        # Confidence data (from JOIN)
        "raw_score": safe_int(trade.get("raw_score")),
        "qualified_score": safe_int(trade.get("qualified_score")),
        "qualification_details": safe_jsonb(trade.get("qualification_details")),
    }


def transform_open_trade(trade: dict) -> dict:
    """
    Transform an open trade record for API response.

    Handles JSONB fields that asyncpg returns as strings:
    - config_snapshot
    - exit_settings
    - qualification_details
    - entry_quote_source
    """
    result = dict(trade)

    # Convert JSONB string fields to dicts
    result["config_snapshot"] = safe_jsonb(trade.get("config_snapshot"))
    result["exit_settings"] = safe_jsonb(trade.get("exit_settings"))
    result["qualification_details"] = safe_jsonb(trade.get("qualification_details"))
    result["entry_quote_source"] = safe_jsonb(trade.get("entry_quote_source"))

    return result


def build_quote_source_metadata(quote) -> Optional[dict]:
    """
    Build source metadata dict from an OptionQuote for API response.

    Args:
        quote: OptionQuote object with source metadata fields

    Returns:
        Dict with source metadata, or None if quote is None
    """
    if quote is None:
        return None

    return {
        "price_source": getattr(quote, "source", "unknown"),
        "price_source_timestamp": (
            quote.source_timestamp.isoformat() if getattr(quote, "source_timestamp", None) else None
        ),
        "greeks_source": getattr(quote, "greeks_source", "unknown"),
        "iv_source": getattr(quote, "iv_source", "unknown"),
        "fallback_chain": getattr(quote, "fallback_chain", None),
    }
