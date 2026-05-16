"""Seed dummy trades into the local development database.

Inserts 4 trades for hand-testing UI flows that need realistic data
(Edit Target modal, pending order edit, dashboard date toggle):

  1. Open MES qty=3 with TP1+TP2+stop (multi-target)
  2. Open MNQ qty=2 with single TP at full qty + stop (Option A path)
  3. Pending MES qty=2 limit order with TP+stop
  4. Closed MES yesterday with a TP-hit exit

Idempotent: deletes any prior seed rows (trading_account='TestSeed')
before inserting. Local DB only (port 5440); refuses to run against
anything else as a safety guard.

Usage:
    python3 apps/api/scripts/seed_dummy_trades.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import asyncpg

LOCAL_DB = {
    "host": "localhost",
    "port": 5440,
    "user": "keryx",
    "password": os.environ.get("KERYX_DB_PASSWORD", "keryx_dev"),
    "database": "keryx",
}

SEED_ACCOUNT = "TestSeed"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def _wipe_prior_seed(conn: asyncpg.Connection) -> int:
    """Remove all trades + dependents for the seed account."""
    ids = await conn.fetch("SELECT id FROM keryx_trades WHERE trading_account = $1", SEED_ACCOUNT)
    if not ids:
        return 0
    id_list = [r["id"] for r in ids]
    await conn.execute("DELETE FROM trade_logs WHERE trade_id = ANY($1::uuid[])", id_list)
    await conn.execute("DELETE FROM trade_exits WHERE trade_id = ANY($1::uuid[])", id_list)
    await conn.execute("DELETE FROM keryx_trades WHERE id = ANY($1::uuid[])", id_list)
    return len(id_list)


async def _insert_open_mes_multi_tp(conn: asyncpg.Connection) -> str:
    trade_id = uuid4()
    entry = Decimal("6050.00")
    exit_settings = {
        "stop_loss": {"price": 6040.0},
        "targets": [
            {
                "level": "tp1",
                "points": 10.0,
                "level_price": 6060.0,
                "quantity": 1,
                "origin": "manual",
                "status": "pending",
            },
            {
                "level": "tp2",
                "points": 25.0,
                "level_price": 6075.0,
                "quantity": 2,
                "origin": "manual",
                "status": "pending",
            },
        ],
    }
    await conn.execute(
        """
        INSERT INTO keryx_trades (
            id, ticker, direction, entry_price, trading_account, status, manual,
            quantity, remaining_quantity, initial_quantity,
            opened_at, exit_settings, bracket_state, price_source
        ) VALUES (
            $1, 'MES', 'long', $2, $3, 'open', true,
            3, 3, 3,
            NOW() - INTERVAL '30 minutes', $4::jsonb, 'open', 'live'
        )
        """,
        trade_id,
        entry,
        SEED_ACCOUNT,
        json.dumps(exit_settings),
    )
    return f"OPEN  MES qty=3 long @ {entry}  TP1=1@6060 TP2=2@6075  stop=6040  id={trade_id}"


async def _insert_open_mnq_single_full_tp(conn: asyncpg.Connection) -> str:
    """Option A path: single TP captures full position quantity."""
    trade_id = uuid4()
    entry = Decimal("25000.00")
    exit_settings = {
        "stop_loss": {"price": 24970.0},
        "targets": [
            {
                "level": "custom",
                "points": 30.0,
                "level_price": 25030.0,
                "quantity": 2,
                "origin": "manual",
                "status": "pending",
            },
            {
                "level": "placeholder",
                "points": 1500.0,
                "level_price": 26500.0,
                "quantity": 1,
                "origin": "placeholder",
                "status": "pending",
            },
        ],
    }
    await conn.execute(
        """
        INSERT INTO keryx_trades (
            id, ticker, direction, entry_price, trading_account, status, manual,
            quantity, remaining_quantity, initial_quantity,
            opened_at, exit_settings, bracket_state, price_source
        ) VALUES (
            $1, 'MNQ', 'long', $2, $3, 'open', true,
            2, 2, 2,
            NOW() - INTERVAL '15 minutes', $4::jsonb, 'open', 'live'
        )
        """,
        trade_id,
        entry,
        SEED_ACCOUNT,
        json.dumps(exit_settings),
    )
    return f"OPEN  MNQ qty=2 long @ {entry}  TP=2@25030 (full qty)  stop=24970  id={trade_id}"


async def _insert_pending_mes(conn: asyncpg.Connection) -> str:
    trade_id = uuid4()
    limit = Decimal("6045.00")
    exit_settings = {
        "stop_loss": {"price": 6035.0},
        "targets": [
            {
                "level": "tp1",
                "points": 8.0,
                "level_price": 6053.0,
                "quantity": 2,
                "origin": "manual",
                "status": "pending",
            },
        ],
    }
    await conn.execute(
        """
        INSERT INTO keryx_trades (
            id, ticker, direction, entry_price, limit_price, trading_account, status, manual,
            quantity, remaining_quantity, initial_quantity,
            opened_at, exit_settings, bracket_state, price_source
        ) VALUES (
            $1, 'MES', 'long', $2, $2, $3, 'pending', true,
            2, 2, 2,
            NOW() - INTERVAL '5 minutes', $4::jsonb, 'pending', 'live'
        )
        """,
        trade_id,
        limit,
        SEED_ACCOUNT,
        json.dumps(exit_settings),
    )
    return f"PEND  MES qty=2 long limit={limit}  TP=2@6053  stop=6035  id={trade_id}"


async def _insert_closed_mes_yesterday(conn: asyncpg.Connection) -> str:
    trade_id = uuid4()
    entry = Decimal("6020.00")
    exit_price = Decimal("6035.00")
    pnl_points = Decimal("15.00")
    opened_at = _utcnow() - timedelta(days=1, hours=2)
    closed_at = opened_at + timedelta(minutes=42)
    exit_settings = {
        "stop_loss": {"price": 6010.0},
        "targets": [
            {
                "level": "rvw_w",
                "points": 15.0,
                "level_price": 6035.0,
                "quantity": 1,
                "origin": "auto",
                "status": "filled",
            },
        ],
    }
    await conn.execute(
        """
        INSERT INTO keryx_trades (
            id, ticker, direction, entry_price, exit_price, trading_account, status, manual,
            quantity, remaining_quantity, initial_quantity, pnl_points,
            opened_at, closed_at, exit_settings, bracket_state, price_source
        ) VALUES (
            $1, 'MES', 'long', $2, $3, $4, 'closed', false,
            1, 0, 1, $5,
            $6, $7, $8::jsonb, 'closed', 'live'
        )
        """,
        trade_id,
        entry,
        exit_price,
        SEED_ACCOUNT,
        pnl_points,
        opened_at,
        closed_at,
        json.dumps(exit_settings),
    )
    return f"CLOSED MES qty=1 long {entry}→{exit_price}  +{pnl_points} pts  id={trade_id}"


async def _main() -> None:
    if LOCAL_DB["port"] != 5440:
        sys.exit("refusing to seed: LOCAL_DB port is not 5440 (local dev)")

    conn = await asyncpg.connect(**LOCAL_DB)
    try:
        cleaned = await _wipe_prior_seed(conn)
        if cleaned:
            print(f"removed {cleaned} prior seed trade(s)")

        results = [
            await _insert_open_mes_multi_tp(conn),
            await _insert_open_mnq_single_full_tp(conn),
            await _insert_pending_mes(conn),
            await _insert_closed_mes_yesterday(conn),
        ]
        for line in results:
            print(line)
        print(f"\nseeded {len(results)} trades under trading_account='{SEED_ACCOUNT}'")
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(_main())
