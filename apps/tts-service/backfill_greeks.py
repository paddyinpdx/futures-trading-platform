#!/usr/bin/env python3
"""
Backfill IV and Gamma values for trades from option_quotes table.

This script finds trades with missing entry_iv, entry_gamma, exit_iv, or exit_gamma
and populates them from the option_quotes table by finding the closest matching quote.
"""

import asyncio
import asyncpg
import os
from datetime import timedelta
from decimal import Decimal


async def backfill_greeks():
    """Backfill missing IV and Gamma values from option_quotes."""

    # Connect to database using DATABASE_URL if available
    database_url = os.environ.get("DATABASE_URL")
    if database_url:
        db_pool = await asyncpg.create_pool(database_url, min_size=1, max_size=5)
    else:
        db_pool = await asyncpg.create_pool(
            host=os.getenv("DB_HOST", "localhost"),
            port=int(os.getenv("DB_PORT", 5432)),
            database=os.getenv("DB_NAME", "keryx"),
            user=os.getenv("DB_USER", "keryx"),
            password=os.getenv("DB_PASSWORD", "keryx_dev"),
            min_size=1,
            max_size=5
        )

    try:
        # Find trades with missing Greeks
        trades = await db_pool.fetch("""
            SELECT id, opened_at, closed_at, ticker, option_type, strike,
                   entry_iv, entry_gamma, exit_iv, exit_gamma, status
            FROM trades
            WHERE entry_iv IS NULL OR entry_gamma IS NULL
               OR (closed_at IS NOT NULL AND (exit_iv IS NULL OR exit_gamma IS NULL))
            ORDER BY opened_at DESC
        """)

        print(f"Found {len(trades)} trades with missing Greeks")

        updated_count = 0
        skipped_count = 0

        for trade in trades:
            trade_id = trade['id']
            # Convert option_type to lowercase single letter for matching option_quotes
            option_type = trade['option_type'].lower()[0]  # 'call' -> 'c', 'put' -> 'p'
            strike = trade['strike']
            opened_at = trade['opened_at']
            closed_at = trade['closed_at']

            # Find entry quote (within ±30 minutes of opened_at, must have non-NULL iv/gamma)
            entry_quote = await db_pool.fetchrow("""
                SELECT iv, gamma, timestamp
                FROM option_quotes
                WHERE option_type = $1
                  AND strike = $2
                  AND timestamp >= $3
                  AND timestamp <= $4
                  AND iv IS NOT NULL
                  AND gamma IS NOT NULL
                ORDER BY ABS(EXTRACT(EPOCH FROM (timestamp - $5)))
                LIMIT 1
            """, option_type, strike,
                 opened_at - timedelta(minutes=30),
                 opened_at + timedelta(minutes=30),
                 opened_at)

            # Find exit quote if trade is closed (within ±30 minutes of closed_at, must have non-NULL iv/gamma)
            exit_quote = None
            if closed_at:
                exit_quote = await db_pool.fetchrow("""
                    SELECT iv, gamma, timestamp
                    FROM option_quotes
                    WHERE option_type = $1
                      AND strike = $2
                      AND timestamp >= $3
                      AND timestamp <= $4
                      AND iv IS NOT NULL
                      AND gamma IS NOT NULL
                    ORDER BY ABS(EXTRACT(EPOCH FROM (timestamp - $5)))
                    LIMIT 1
                """, option_type, strike,
                     closed_at - timedelta(minutes=30),
                     closed_at + timedelta(minutes=30),
                     closed_at)

            # Update trade if we found quotes
            if entry_quote or exit_quote:
                update_parts = []
                values = []
                param_idx = 1

                if entry_quote and (trade['entry_iv'] is None or trade['entry_gamma'] is None):
                    if entry_quote['iv'] is not None:
                        update_parts.append(f"entry_iv = ${param_idx}")
                        values.append(entry_quote['iv'])
                        param_idx += 1
                    if entry_quote['gamma'] is not None:
                        update_parts.append(f"entry_gamma = ${param_idx}")
                        values.append(entry_quote['gamma'])
                        param_idx += 1

                if exit_quote and closed_at and (trade['exit_iv'] is None or trade['exit_gamma'] is None):
                    if exit_quote['iv'] is not None:
                        update_parts.append(f"exit_iv = ${param_idx}")
                        values.append(exit_quote['iv'])
                        param_idx += 1
                    if exit_quote['gamma'] is not None:
                        update_parts.append(f"exit_gamma = ${param_idx}")
                        values.append(exit_quote['gamma'])
                        param_idx += 1

                if update_parts:
                    values.append(trade_id)
                    query = f"""
                        UPDATE trades
                        SET {', '.join(update_parts)}
                        WHERE id = ${param_idx}
                    """

                    await db_pool.execute(query, *values)
                    updated_count += 1

                    print(f"✓ Updated trade {trade_id} (opened: {opened_at})")
                    if entry_quote:
                        print(f"  Entry: IV={entry_quote['iv']}, Gamma={entry_quote['gamma']}")
                    if exit_quote:
                        print(f"  Exit: IV={exit_quote['iv']}, Gamma={exit_quote['gamma']}")
                else:
                    skipped_count += 1
            else:
                skipped_count += 1
                print(f"✗ No matching quotes found for trade {trade_id} (opened: {opened_at})")

        print(f"\nBackfill complete:")
        print(f"  Updated: {updated_count} trades")
        print(f"  Skipped: {skipped_count} trades (no matching quotes)")

    finally:
        await db_pool.close()


if __name__ == "__main__":
    asyncio.run(backfill_greeks())
