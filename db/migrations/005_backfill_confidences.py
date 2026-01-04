#!/usr/bin/env python3
"""
Backfill migration script for confidence tracking.

This script:
1. Finds all existing trade_alerts and trades with confidence values but no confidence_id
2. Creates confidence records for them
3. Links the confidence records back to trade_alerts and trades

Usage:
    python3 005_backfill_confidences.py
"""

import asyncio
import asyncpg
import json
import os
from datetime import datetime


async def backfill_confidences():
    """Backfill confidence records for existing alerts and trades."""

    # Database connection
    db_url = os.getenv("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/trading")

    print("Connecting to database...")
    conn = await asyncpg.connect(db_url)

    try:
        # Step 1: Backfill trade alerts
        print("\n=== Backfilling Trade Alerts ===")

        # Find trade_alerts with confidence but no confidence_id
        alerts_to_backfill = await conn.fetch("""
            SELECT id, confidence
            FROM trade_alerts
            WHERE confidence IS NOT NULL
            AND confidence_id IS NULL
        """)

        print(f"Found {len(alerts_to_backfill)} alerts to backfill")

        alert_count = 0
        for alert in alerts_to_backfill:
            alert_id = alert["id"]
            confidence = alert["confidence"]
            # For alerts, we don't have original_confidence, so use confidence for both
            original_confidence = confidence

            # Create confidence record
            qualification_details = json.dumps(
                {
                    "action": "backfilled",
                    "skip_reason": None,
                    "tags": ["backfilled"],
                    "stop_loss_pct": None,
                    "profit_target_pct": None,
                    "nearest_support": None,
                    "nearest_resistance": None,
                    "confluence_count": 0,
                    "directional_bias": None,
                    "backfilled_at": datetime.utcnow().isoformat(),
                }
            )

            confidence_id = await conn.fetchval(
                """
                INSERT INTO confidences (alert_id, raw_score, qualified_score, qualification_details)
                VALUES ($1, $2, $3, $4)
                RETURNING id
            """,
                alert_id,
                int(original_confidence),
                int(confidence),
                qualification_details,
            )

            # Update trade_alert with confidence_id
            await conn.execute(
                """
                UPDATE trade_alerts
                SET confidence_id = $1
                WHERE id = $2
            """,
                confidence_id,
                alert_id,
            )

            alert_count += 1
            if alert_count % 100 == 0:
                print(f"  Processed {alert_count}/{len(alerts_to_backfill)} alerts...")

        print(f"✓ Backfilled {alert_count} alerts")

        # Step 2: Backfill trades
        print("\n=== Backfilling Trades ===")

        # Find trades with confidence but no confidence_id
        trades_to_backfill = await conn.fetch("""
            SELECT t.id, t.alert_id, t.confidence, t.original_confidence
            FROM trades t
            WHERE t.confidence IS NOT NULL
            AND t.confidence_id IS NULL
        """)

        print(f"Found {len(trades_to_backfill)} trades to backfill")

        trade_count = 0
        for trade in trades_to_backfill:
            trade_id = trade["id"]
            alert_id = trade["alert_id"]
            confidence = trade["confidence"]
            original_confidence = trade.get("original_confidence") or confidence

            # First, check if the trade_alert already has a confidence_id
            alert_confidence_id = await conn.fetchval(
                """
                SELECT confidence_id FROM trade_alerts WHERE id = $1
            """,
                alert_id,
            )

            if alert_confidence_id:
                # Use the existing confidence record from the alert
                confidence_id = alert_confidence_id
            else:
                # Create a new confidence record
                qualification_details = json.dumps(
                    {
                        "action": "backfilled",
                        "skip_reason": None,
                        "tags": ["backfilled"],
                        "stop_loss_pct": None,
                        "profit_target_pct": None,
                        "nearest_support": None,
                        "nearest_resistance": None,
                        "confluence_count": 0,
                        "directional_bias": None,
                        "backfilled_at": datetime.utcnow().isoformat(),
                    }
                )

                confidence_id = await conn.fetchval(
                    """
                    INSERT INTO confidences (alert_id, raw_score, qualified_score, qualification_details)
                    VALUES ($1, $2, $3, $4)
                    RETURNING id
                """,
                    alert_id,
                    int(original_confidence),
                    int(confidence),
                    qualification_details,
                )

            # Update trade with confidence_id
            await conn.execute(
                """
                UPDATE trades
                SET confidence_id = $1
                WHERE id = $2
            """,
                confidence_id,
                trade_id,
            )

            trade_count += 1
            if trade_count % 100 == 0:
                print(f"  Processed {trade_count}/{len(trades_to_backfill)} trades...")

        print(f"✓ Backfilled {trade_count} trades")

        # Step 3: Summary
        print("\n=== Summary ===")
        total_confidences = await conn.fetchval("SELECT COUNT(*) FROM confidences")
        total_alerts_with_confidence = await conn.fetchval(
            "SELECT COUNT(*) FROM trade_alerts WHERE confidence_id IS NOT NULL"
        )
        total_trades_with_confidence = await conn.fetchval(
            "SELECT COUNT(*) FROM trades WHERE confidence_id IS NOT NULL"
        )

        print(f"Total confidence records: {total_confidences}")
        print(f"Alerts with confidence_id: {total_alerts_with_confidence}")
        print(f"Trades with confidence_id: {total_trades_with_confidence}")
        print("\n✓ Backfill complete!")

    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(backfill_confidences())
