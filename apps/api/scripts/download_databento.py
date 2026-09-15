"""
Download historical data from Databento and ingest into prices table.

Usage:
    export DATABENTO_API_KEY=your_key_here
    cd apps/api
    python3 scripts/download_databento.py --contract MESM6 --start 2026-03-16 --end 2026-06-15
    python3 scripts/download_databento.py --contract MNQM6 --start 2026-03-16 --end 2026-06-15

This downloads a specific contract's 1-second OHLCV bars from Databento,
downsamples to 5-second intervals, saves to CSV, then bulk loads into database
(tagging every row with its contract_ticker). Ingests into the local db.
"""

import argparse
import asyncio
import os
import re
from datetime import date, timedelta
from pathlib import Path

import asyncpg
import databento as db
import pandas as pd

DATA_DIR = Path(__file__).parent.parent / "data" / "databento"

# Specific contract: MNQM6, MESH26, MNQM2026, etc.
# Downloads are always per-contract so every prices row carries a real
# contract_ticker — the key the rollover-offset map is built on. Continuous
# (.v.0) symbols are intentionally NOT supported: they leave contract_ticker
# NULL, which reads back with a zero offset and silently skips roll adjustment.
_CONTRACT_RE = re.compile(r"^(MES|MNQ)([HMUZ])(\d{1,4})$")


async def get_db_connection():
    """Get database connection to the local Keryx db.

    The Linode/prod host and its Tailscale access were decommissioned 2026-07-21;
    everything now runs from docker-compose on the laptop, so this ingests into the
    local postgres container (localhost:5440, keryx/keryx_dev).
    """
    return await asyncpg.connect(
        host="localhost",
        port=5440,
        user="keryx",
        password=os.environ.get("KERYX_DB_PASSWORD", "keryx_dev"),
        database="keryx",
    )


async def bulk_ingest_from_csv(csv_path: Path, ticker: str, contract_ticker: str | None = None):
    """Bulk load prices from CSV using efficient batch inserts."""
    print(f"Loading CSV: {csv_path}")
    if contract_ticker:
        print(f"  contract_ticker: {contract_ticker}")

    # Read CSV in chunks to handle large files
    chunk_size = 100_000
    total_inserted = 0

    conn = await get_db_connection()

    try:
        for chunk_num, chunk in enumerate(pd.read_csv(csv_path, chunksize=chunk_size)):
            # Prepare records for batch insert
            records = [
                (
                    pd.to_datetime(row["ts_event"]),
                    ticker,
                    float(row["close"]),
                    "DATABENTO",
                    int(row["volume"]) if pd.notna(row.get("volume")) else None,
                    contract_ticker,
                )
                for _, row in chunk.iterrows()
            ]

            # Use copy_records_to_table for fast bulk insert
            # But since we need ON CONFLICT, use executemany with larger batches
            await conn.executemany(
                """
                INSERT INTO prices (created_at, ticker, price, source, volume, contract_ticker)
                VALUES ($1, $2, $3, $4, $5, $6)
                ON CONFLICT (ticker, created_at, source)
                DO UPDATE SET volume = EXCLUDED.volume, contract_ticker = EXCLUDED.contract_ticker
                """,
                records,
            )

            total_inserted += len(records)
            print(f"  Chunk {chunk_num + 1}: inserted {total_inserted:,} records so far...")

        print(f"Total inserted: {total_inserted:,} records")

    finally:
        await conn.close()

    return total_inserted


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(
        description="Download historical data from Databento and ingest into prices table."
    )
    parser.add_argument(
        "--contract",
        required=True,
        help="Specific contract to download, e.g. MNQM6 / MESH26. Stores contract_ticker on prices.",
    )
    parser.add_argument(
        "--start",
        default="2025-01-01",
        help="Start date (YYYY-MM-DD). Default: 2025-01-01",
    )
    parser.add_argument(
        "--end",
        default="2025-04-20",
        help="End date inclusive (YYYY-MM-DD). Default: 2025-04-20",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Skip interactive confirmations (auto-approve cost and CSV reuse)",
    )
    return parser.parse_args()


async def main():
    args = parse_args()

    match = _CONTRACT_RE.match(args.contract)
    if not match:
        print(f"ERROR: Invalid contract format: {args.contract}")
        print("  Expected format: MNQM6, MESH26, etc.")
        return
    ticker, month, yr = match.groups()
    # Stored contract_ticker is canonical 2-digit year (MESH26) to match the
    # existing DATABENTO rows and the rollover offset map. Databento's GLBX raw
    # symbol wants the 1-digit year (MESH6) — 2-digit is rejected (422).
    year2 = yr if len(yr) == 2 else f"2{yr}" if len(yr) == 1 else yr[-2:]
    contract_ticker = f"{ticker}{month}{year2}"
    databento_symbol = f"{ticker}{month}{year2[-1]}"
    stype_in = "raw_symbol"
    print(f"Downloading {databento_symbol}, storing contract_ticker {contract_ticker}")

    # Check for API key
    api_key = os.environ.get("DATABENTO_API_KEY")
    if not api_key:
        print("ERROR: Set DATABENTO_API_KEY environment variable")
        print("  export DATABENTO_API_KEY=your_key_here")
        return

    # Create data directory
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    # Initialize client
    client = db.Historical(api_key)

    start_date = args.start
    end_date = args.end

    # Databento API uses exclusive end date — add one day so --end is inclusive
    api_end_date = str(date.fromisoformat(end_date) + timedelta(days=1))

    csv_filename = f"{contract_ticker.lower()}_ohlcv_5s_{start_date}_to_{end_date}.csv"
    csv_path = DATA_DIR / csv_filename

    # Check if CSV already exists (skip download if so)
    if csv_path.exists():
        print(f"CSV already exists: {csv_path}")
        print(f"Size: {csv_path.stat().st_size / 1e6:.1f} MB")
        response = "y" if args.yes else input("Use existing CSV? (y/n): ")
        if response.lower() == "y":
            await bulk_ingest_from_csv(csv_path, ticker, contract_ticker)
            return

    print(
        f"Downloading {databento_symbol} OHLCV-1s data from {start_date} to {end_date} (inclusive, will downsample to 5s)"
    )
    print("This may take a few minutes and use Databento credits...")

    # Get cost estimate
    try:
        cost = client.metadata.get_cost(
            dataset="GLBX.MDP3",
            symbols=[databento_symbol],
            stype_in=stype_in,
            schema="ohlcv-1s",
            start=start_date,
            end=api_end_date,
        )
        print(f"\nEstimated cost: ${cost:.2f}")

        response = "y" if args.yes else input("Proceed with download? (y/n): ")
        if response.lower() != "y":
            print("Aborted.")
            return
    except Exception as e:  # noqa: BLE001 - CLI tool error handling
        print(f"ERROR: Could not get cost estimate: {e}")
        print("Cannot proceed without knowing the cost. Please try again later.")
        return

    # Download data
    print("\nDownloading data...")
    try:
        data = client.timeseries.get_range(
            dataset="GLBX.MDP3",
            symbols=[databento_symbol],
            stype_in=stype_in,
            schema="ohlcv-1s",
            start=start_date,
            end=api_end_date,
        )

        # Convert to DataFrame and downsample 1s → 5s
        df = data.to_df()
        print(f"Downloaded {len(df):,} 1s records")

        df = (
            df.resample("5s")
            .agg(
                {
                    "open": "first",
                    "high": "max",
                    "low": "min",
                    "close": "last",
                    "volume": "sum",
                }
            )
            .dropna(subset=["open"])
        )
        print(f"Downsampled to {len(df):,} 5s records")

        if df.empty:
            print("No data returned!")
            return

        # Show sample
        print("\nSample data:")
        print(df.head())

    except Exception as e:  # noqa: BLE001 - CLI tool error handling
        print(f"Download failed: {e}")
        return

    # Save to CSV first (so we don't lose it!)
    print(f"\nSaving to CSV: {csv_path}")
    df_reset = df.reset_index()
    df_reset.to_csv(csv_path, index=False)
    print(f"Saved {len(df_reset):,} records ({csv_path.stat().st_size / 1e6:.1f} MB)")

    # Now ingest into database
    print("\nIngesting into database...")
    await bulk_ingest_from_csv(csv_path, ticker, contract_ticker)

    # Verify
    conn = await get_db_connection()
    count = await conn.fetchval(
        "SELECT COUNT(*) FROM prices WHERE ticker = $1 AND source = 'DATABENTO'",
        ticker,
    )
    await conn.close()
    print(f"\nTotal {ticker} DATABENTO records in database: {count:,}")
    print("Done!")


if __name__ == "__main__":
    asyncio.run(main())
