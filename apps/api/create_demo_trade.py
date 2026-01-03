#!/usr/bin/env python3
"""
Create a demo historical trade for testing SPX Target/Stop editor.
"""

import asyncio
import asyncpg
import os
from datetime import datetime
from decimal import Decimal
from uuid import uuid4

async def create_demo_trade():
    """Create a demo open trade from Dec 18, 2024."""

    # Connect to database
    database_url = os.environ.get("DATABASE_URL")
    if database_url:
        db_pool = await asyncpg.create_pool(database_url, min_size=1, max_size=5)
    else:
        db_pool = await asyncpg.create_pool(
            host=os.getenv("DB_HOST", "localhost"),
            port=int(os.getenv("DB_PORT", 5432)),
            database=os.getenv("DB_NAME", "keryx"),
            user=os.getenv("DB_USER", "postgres"),
            password=os.getenv("DB_PASSWORD", ""),
            min_size=1,
            max_size=5
        )

    try:
        # First, insert an alert
        alert_id = uuid4()
        await db_pool.execute("""
            INSERT INTO alerts (id, timestamp, ticker, alert_type, direction, price, confidence, message)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
        """,
            alert_id,
            datetime(2024, 12, 18, 10, 30, 0),
            'SPX',
            'manual',
            'bullish',
            Decimal('6040.50'),
            75,
            'Demo trade for testing'
        )
        print(f"✓ Created alert: {alert_id}")

        # Insert the trade
        trade_id = uuid4()
        await db_pool.execute("""
            INSERT INTO trades (
                id, alert_id, opened_at, ticker, schwab_account, direction, option_type, strike,
                entry_price, entry_option_price, entry_delta, confidence, original_confidence,
                management_mode, target_mode, spx_stop_loss, stop_loss_pct, status, price_source
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19)
        """,
            trade_id,
            alert_id,
            datetime(2024, 12, 18, 10, 30, 0),
            'SPX',
            'Demo',
            'bullish',
            'call',
            Decimal('6050.00'),
            Decimal('6040.50'),
            Decimal('12.50'),
            Decimal('0.65'),
            75,
            75,
            'runner',
            'spx_price',
            Decimal('6020.00'),
            Decimal('30.0'),  # Legacy stop_loss_pct (required but not used in SPX mode)
            'open',
            'simulated'
        )

        print(f"✓ Created demo trade: {trade_id}")
        print(f"  Type: CALL (bullish)")
        print(f"  Strike: $6050.00")
        print(f"  Entry Price: $6040.50")
        print(f"  Entry Option Price: $12.50")
        print(f"  Stop Loss: $6020.00")
        print(f"  Status: open")
        print(f"\n✓ Demo trade ready! Check the Dashboard to see it.")

    finally:
        await db_pool.close()

if __name__ == "__main__":
    asyncio.run(create_demo_trade())
