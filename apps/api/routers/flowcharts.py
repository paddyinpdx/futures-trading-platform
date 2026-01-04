"""
Flowcharts Router

Handles signal qualification flowchart generation for alerts and confidence records.
"""

import json
from uuid import UUID

from fastapi import APIRouter, Depends

from utils.dependencies import get_db, get_trading_engine, get_price_cache
from utils.logger import log_info

router = APIRouter(tags=["Flowcharts"])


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
        get_levels_at_timestamp,
        get_fvg_zones_at_timestamp,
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

    # Re-run qualification
    qualification_result = engine.qualifier.process(
        alert={"direction": direction, "confidence": raw_confidence, "price": price},
        levels=levels,
        current_price=price,
        fvg_zones=fvg_zones,
        market_conditions=market_conditions,
        level_ticker=level_ticker,
        get_price_func=get_cached_price,
    )

    return qualification_result.flowchart_trace


@router.get("/alerts/{alert_id}/flowchart")
async def get_alert_flowchart(
    alert_id: str,
    format: str = "json",
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
    price_cache=Depends(get_price_cache),
):
    """
    Get signal qualification flowchart for an alert.

    Args:
        alert_id: UUID of the alert
        format: Output format - "json" (default) or "mermaid"

    Returns:
        Flowchart data in requested format
    """
    try:
        alert_uuid = UUID(alert_id)
    except ValueError:
        return {"error": "Invalid alert_id format"}

    # Fetch confidence record and alert data by alert_id
    row = await db.fetchrow(
        """
        SELECT
            c.*,
            a.ticker,
            a.direction,
            a.tv_alert_message,
            a.price,
            a.created_at
        FROM trade_alert_confidences c
        JOIN trade_alerts a ON c.alert_id = a.id
        WHERE a.id = $1
    """,
        alert_uuid,
    )

    if not row:
        return {"error": "No confidence record found for this alert"}

    trace = row["qualification_trace"]

    # Parse JSON string if needed
    if isinstance(trace, str):
        trace = json.loads(trace)

    # If trace is missing, regenerate it from historical data
    if not trace:
        log_info(f"Regenerating qualification trace for alert {alert_id}")

        trace = await _regenerate_trace(db, engine, price_cache, row)

        if not trace:
            return {"error": "Failed to regenerate flowchart trace"}

        # Save regenerated trace back to database
        await db.execute(
            """
            UPDATE trade_alert_confidences
            SET qualification_trace = $1
            WHERE alert_id = $2
        """,
            json.dumps(trace),
            alert_uuid,
        )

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


@router.get("/confidences/{confidence_id}/flowchart")
async def get_confidence_flowchart(
    confidence_id: str,
    format: str = "json",
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
    price_cache=Depends(get_price_cache),
):
    """
    Get signal qualification flowchart for a confidence record.

    Args:
        confidence_id: UUID of the confidence record
        format: Output format - "json" (default) or "mermaid"

    Returns:
        Flowchart data in requested format
    """
    try:
        confidence_uuid = UUID(confidence_id)
    except ValueError:
        return {"error": "Invalid confidence_id format"}

    # Fetch confidence record with flowchart trace
    row = await db.fetchrow(
        """
        SELECT
            c.*,
            a.ticker,
            a.direction,
            a.tv_alert_message,
            a.price,
            a.created_at
        FROM trade_alert_confidences c
        JOIN trade_alerts a ON c.alert_id = a.id
        WHERE c.id = $1
    """,
        confidence_uuid,
    )

    if not row:
        return {"error": "Confidence record not found"}

    trace = row["qualification_trace"]

    # Parse JSON string if needed
    if isinstance(trace, str):
        trace = json.loads(trace)

    # If trace is missing, regenerate it from historical data
    if not trace:
        log_info(f"Regenerating qualification trace for confidence {confidence_id}")

        trace = await _regenerate_trace(db, engine, price_cache, row)

        if not trace:
            return {"error": "Failed to regenerate flowchart trace"}

        # Save regenerated trace back to database
        await db.execute(
            """
            UPDATE trade_alert_confidences
            SET qualification_trace = $1
            WHERE id = $2
        """,
            json.dumps(trace),
            confidence_uuid,
        )

        log_info(f"Successfully regenerated and saved trace for confidence {confidence_id}")

    if format == "mermaid":
        return _generate_mermaid_flowchart(trace)
    else:
        # Return JSON format
        return {
            "format": "json",
            "confidence_id": confidence_id,
            "ticker": row["ticker"],
            "direction": row["direction"],
            "raw_score": row["raw_score"],
            "qualified_score": row["qualified_score"],
            "flowchart": trace,
            "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
        }
