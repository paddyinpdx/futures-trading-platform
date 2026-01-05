"""
Alerts Router

Handles alert queries, indicator versions, skipped signals, and flowcharts.
"""

import json
from typing import Literal

from fastapi import APIRouter, Depends, Query

from repositories import Repositories
from utils.dependencies import get_db, get_price_cache, get_repositories, get_trading_engine
from utils.exceptions import NotFoundError, ValidationError
from utils.logger import log_info
from utils.validation import parse_date_param, parse_uuid

router = APIRouter(prefix="/alerts", tags=["Alerts"])


def _format_trade_alert(alert: dict) -> dict:
    """Format a trade alert for frontend compatibility."""
    alert_dict = dict(alert)
    # Map 'traded' to 'has_trade' for frontend compatibility
    if "traded" in alert_dict:
        alert_dict["has_trade"] = alert_dict.pop("traded")
    # Map tv_alert_message to message for frontend compatibility
    if "tv_alert_message" in alert_dict:
        alert_dict["message"] = alert_dict.pop("tv_alert_message")
    alert_dict["alert_type"] = "trade"
    return alert_dict


def _format_level_alert(alert: dict) -> dict:
    """Format a level alert for frontend compatibility."""
    alert_dict = dict(alert)
    alert_dict["alert_type"] = "level"
    # Map tv_alert_message to message for frontend compatibility
    if "tv_alert_message" in alert_dict:
        alert_dict["message"] = alert_dict.pop("tv_alert_message")
    return alert_dict


@router.get("")
async def get_alerts(
    limit: int = Query(
        default=100, ge=1, le=1000, description="Maximum number of alerts to return"
    ),
    offset: int = Query(default=0, ge=0, description="Number of alerts to skip"),
    alert_type: Literal["trade", "level"] = Query(
        default="trade", description="Type of alerts to return"
    ),
    start_date: str = Query(default=None, description="Filter from this date (YYYY-MM-DD) in PT"),
    end_date: str = Query(default=None, description="Filter to this date (YYYY-MM-DD) in PT"),
    repos: Repositories = Depends(get_repositories),
):
    """
    Get recent alerts with optional filtering.
    """
    parsed_start = parse_date_param(start_date, "start_date")
    parsed_end = parse_date_param(end_date, "end_date")

    if alert_type == "level":
        alerts = await repos.alerts.get_level_alerts(
            start_date=parsed_start, end_date=parsed_end, limit=limit, offset=offset
        )
        items = [_format_level_alert(a) for a in alerts]
    else:
        alerts = await repos.alerts.get_trade_alerts(
            start_date=parsed_start, end_date=parsed_end, limit=limit, offset=offset
        )
        items = [_format_trade_alert(a) for a in alerts]

    return {"items": items, "count": len(items), "limit": limit, "offset": offset}


@router.get("/indicator-versions")
async def get_indicator_versions(
    source: str = Query(default="REV", description="Alert source to filter by"),
    repos: Repositories = Depends(get_repositories),
):
    """
    Get alert counts by source.
    """
    versions = await repos.alerts.get_indicator_versions(source)
    return {"items": versions, "count": len(versions)}


@router.get("/skipped")
async def get_skipped_alerts(
    limit: int = Query(default=100, ge=0),
    offset: int = Query(default=0, ge=0),
    repos: Repositories = Depends(get_repositories),
):
    """
    Get trade alerts that were skipped by qualification.

    Returns alerts with confidence records where action = 'skip',
    including the full qualification details showing why they were skipped.

    Args:
        limit: Maximum number of alerts to return (default 100)
        offset: Number of alerts to skip (default 0)

    Returns:
        List of skipped alerts with qualification details
    """
    skipped = await repos.alerts.get_skipped_alerts(limit, offset)
    return {"skipped_alerts": skipped, "count": len(skipped)}


# ============= Flowchart Functions =============


def _generate_mermaid_flowchart(trace: dict) -> dict:
    """
    Generate Mermaid flowchart from trace data.

    Args:
        trace: The qualification trace with nodes, path, and metadata

    Returns:
        dict with format, flowchart string, and metadata
    """
    nodes = trace.get("nodes", [])
    path = trace.get("path", [])
    metadata = trace.get("metadata", {})

    mermaid_lines = ["flowchart TD"]

    # Add node definitions
    for node in nodes:
        node_id = node["id"]
        # Replace newlines with <br/> and escape quotes for Mermaid
        label = (
            node["label"]
            .replace("\\n", "<br/>")  # Replace literal \n strings first
            .replace("\n", "<br/>")  # Replace actual newline characters
            .replace('"', "#quot;")  # Escape quotes for Mermaid
        )

        # Choose node shape based on type - wrap labels in quotes for proper escaping
        if node["type"] == "start" or node["type"] == "end":
            shape = f'(["{label}"])'
        elif node["type"] == "decision":
            shape = f'{{{{"{label}"}}}}'
        elif node["type"] == "blocker":
            shape = f'[/"{label}"/]'
        else:  # process
            shape = f'["{label}"]'

        mermaid_lines.append(f"    {node_id}{shape}")

    # Add edges
    for i in range(len(path) - 1):
        current_id = path[i]
        next_id = path[i + 1]
        mermaid_lines.append(f"    {current_id} --> {next_id}")

    # Add styling based on adjustment (upgrade/downgrade/neutral)
    mermaid_lines.append("")
    mermaid_lines.append(
        "    classDef startBullish fill:#fff,stroke:#4caf50,stroke-width:3px,color:#4caf50"
    )
    mermaid_lines.append(
        "    classDef startBearish fill:#fff,stroke:#e53935,stroke-width:3px,color:#e53935"
    )
    mermaid_lines.append(
        "    classDef endUpgrade fill:#c8e6c9,stroke:#4caf50,stroke-width:3px,color:#000"
    )
    mermaid_lines.append(
        "    classDef endDowngrade fill:#ffcdd2,stroke:#e53935,stroke-width:3px,color:#000"
    )
    mermaid_lines.append(
        "    classDef endNeutral fill:#fff,stroke:#666,stroke-width:3px,color:#000"
    )
    mermaid_lines.append(
        "    classDef upgrade fill:#c8e6c9,stroke:#4caf50,stroke-width:2px,color:#000"
    )
    mermaid_lines.append(
        "    classDef downgrade fill:#ffcdd2,stroke:#e53935,stroke-width:2px,color:#000"
    )
    mermaid_lines.append(
        "    classDef neutral fill:#bbdefb,stroke:#1976d2,stroke-width:2px,color:#000"
    )
    mermaid_lines.append(
        "    classDef blocker fill:#ffebee,stroke:#f44336,stroke-width:3px,color:#000"
    )

    # Apply classes based on node type and adjustment
    for node in nodes:
        if node["type"] == "start":
            # Color start node based on signal direction
            direction = metadata.get("signal_direction", "").lower()
            if direction == "bullish":
                mermaid_lines.append(f"    class {node['id']} startBullish")
            else:
                mermaid_lines.append(f"    class {node['id']} startBearish")
        elif node["type"] == "end":
            # Color end node based on total adjustment
            total_adj = metadata.get("total_adjustment", 0)
            if total_adj > 0:
                mermaid_lines.append(f"    class {node['id']} endUpgrade")
            elif total_adj < 0:
                mermaid_lines.append(f"    class {node['id']} endDowngrade")
            else:
                mermaid_lines.append(f"    class {node['id']} endNeutral")
        elif node["type"] == "blocker":
            mermaid_lines.append(f"    class {node['id']} blocker")
        else:
            # Color by adjustment: green for upgrade, red for downgrade, blue for neutral
            adjustment = node.get("metadata", {}).get("adjustment", 0)
            if adjustment > 0:
                mermaid_lines.append(f"    class {node['id']} upgrade")
            elif adjustment < 0:
                mermaid_lines.append(f"    class {node['id']} downgrade")
            else:
                mermaid_lines.append(f"    class {node['id']} neutral")

    return {"format": "mermaid", "flowchart": "\n".join(mermaid_lines), "metadata": metadata}


async def _regenerate_trace(db, engine, price_cache: dict, row: dict) -> dict:
    """
    Regenerate qualification trace from historical data.

    Args:
        db: Database pool
        engine: Trading engine
        price_cache: Price cache for get_price_func
        row: Database row with ticker, created_at, direction, price, raw_score

    Returns:
        The regenerated flowchart trace
    """
    from core.trade_alert_qualifier import (
        get_fvg_zones_at_timestamp,
        get_levels_at_timestamp,
        get_market_conditions_at_timestamp,
        map_ticker_for_levels,
    )

    ticker = row["ticker"]
    created_at = row["created_at"]
    direction = row["direction"]
    price = float(row["price"]) if row["price"] else 0
    raw_confidence = row["raw_score"]

    levels = await get_levels_at_timestamp(db, ticker, created_at)
    fvg_zones = await get_fvg_zones_at_timestamp(db, ticker, created_at)
    market_conditions = await get_market_conditions_at_timestamp(db, ticker, created_at)
    level_ticker = map_ticker_for_levels(ticker)

    # Helper to get cached price
    def get_cached_price(t: str):
        return price_cache.get(t)

    # Re-run qualification (qualifier is now in signal_service after Phase 3 extraction)
    qualification_result = engine.signal_service.qualifier.process(
        alert={"direction": direction, "confidence": raw_confidence, "price": price},
        levels=levels,
        current_price=price,
        fvg_zones=fvg_zones,
        market_conditions=market_conditions,
        level_ticker=level_ticker,
        get_price_func=get_cached_price,
    )

    return qualification_result.flowchart_trace


@router.get(
    "/{alert_id}/flowchart",
    summary="Get Trade Alert Confidence Flowchart",
    description="Get signal qualification flowchart showing how confidence was adjusted for a trade alert.",
)
async def get_alert_flowchart(
    alert_id: str,
    format: Literal["json", "mermaid"] = Query(
        default="json", description="Output format for the flowchart"
    ),
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
    price_cache=Depends(get_price_cache),
    repos: Repositories = Depends(get_repositories),
):
    """
    Get signal qualification flowchart for a trade alert.

    Shows how the raw confidence score was adjusted through the qualification
    process based on proximity to levels, market conditions, and other factors.
    """
    alert_uuid = parse_uuid(alert_id, "alert_id")

    # Fetch confidence record and alert data via repository
    row = await repos.alerts.get_confidence_with_alert(alert_uuid)

    if not row:
        raise NotFoundError(
            "No confidence record found for this alert",
            code="CONFIDENCE_NOT_FOUND",
            details={"alert_id": alert_id},
        )

    trace = row["qualification_trace"]

    # Parse JSON string if needed
    if isinstance(trace, str):
        trace = json.loads(trace)

    # If trace is missing, regenerate it from historical data
    if not trace:
        log_info(f"Regenerating qualification trace for alert {alert_id}")

        trace = await _regenerate_trace(db, engine, price_cache, row)

        if not trace:
            raise ValidationError(
                "Failed to regenerate flowchart trace",
                code="TRACE_REGENERATION_FAILED",
                details={"alert_id": alert_id},
            )

        # Save regenerated trace via repository
        await repos.alerts.update_qualification_trace(alert_uuid, json.dumps(trace))

        log_info(f"Successfully regenerated and saved trace for alert {alert_id}")

    if format == "mermaid":
        return _generate_mermaid_flowchart(trace)
    else:
        # Return JSON format
        return {
            "format": "json",
            "alert_id": alert_id,
            "ticker": row["ticker"],
            "direction": row["direction"],
            "raw_score": row["raw_score"],
            "qualified_score": row["qualified_score"],
            "flowchart": trace,
            "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
        }
