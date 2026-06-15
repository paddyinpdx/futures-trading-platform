"""
Compute contract rollover price offsets from Databento.

For each historical roll, downloads 1 day of data for both the old and new
contract, matches timestamps, and computes the average price spread.

Usage:
    export DATABENTO_API_KEY=your_key_here
    cd apps/api
    python3 scripts/compute_roll_offsets.py
    python3 scripts/compute_roll_offsets.py --ticker MNQ
    python3 scripts/compute_roll_offsets.py --dry-run   # show cost estimates only

Output: SQL UPDATE statements to populate the offset column in contract_rollovers.
"""

import argparse
import os
from datetime import date

import databento as db

# Roll schedule: (roll_date, expiry_month, expiry_year)
# expiry_month/year = the contract that IS EXPIRING (being rolled out of).
# The new contract is the next quarter.
ROLLS = [
    (date(2024, 12, 16), "Z", 24),
    (date(2025, 3, 17), "H", 25),
    (date(2025, 6, 16), "M", 25),
    (date(2025, 9, 15), "U", 25),
    (date(2025, 12, 15), "Z", 25),
    (date(2026, 3, 16), "H", 26),
    (date(2026, 6, 15), "M", 26),
]

# Next quarter's month code
NEXT_MONTH = {"H": "M", "M": "U", "U": "Z", "Z": "H"}
# Year adjustment: rolling out of Z means new contract is H of next year
NEXT_YEAR = {"H": 0, "M": 0, "U": 0, "Z": 1}


def contract_symbol(ticker: str, month: str, year: int) -> str:
    """Build Databento raw_symbol from components. E.g., MNQ, H, 25 -> MNQH5."""
    return f"{ticker}{month}{year % 10}"


def get_new_contract(ticker: str, old_month: str, old_year: int) -> str:
    """Derive the new contract symbol from the expiring contract."""
    new_month = NEXT_MONTH[old_month]
    new_year = old_year + NEXT_YEAR[old_month]
    return contract_symbol(ticker, new_month, new_year)


def compute_offset_for_roll(
    client: db.Historical,
    ticker: str,
    roll_date: date,
    old_symbol: str,
    new_symbol: str,
    dry_run: bool = False,
) -> float | None:
    """Download 1 day of data for both contracts and compute the average spread.

    Queries the Thursday before the roll date — both contracts should have
    good liquidity then (roll week, before the actual switch).
    """

    # Query 10 minutes during RTH on roll date (16:00-16:10 UTC = 11:00-11:10 ET)
    # Both contracts have good liquidity during RTH on roll day.
    query_start = f"{roll_date}T16:00"
    query_end = f"{roll_date}T16:10"

    if dry_run:
        for sym in [old_symbol, new_symbol]:
            try:
                cost = client.metadata.get_cost(
                    dataset="GLBX.MDP3",
                    symbols=[sym],
                    stype_in="raw_symbol",
                    schema="ohlcv-1s",
                    start=query_start,
                    end=query_end,
                )
                print(f"    {sym} cost: ${cost:.4f}")
            except Exception as e:
                print(f"    {sym}: {e}")
        return None

    try:
        old_data = client.timeseries.get_range(
            dataset="GLBX.MDP3",
            symbols=[old_symbol],
            stype_in="raw_symbol",
            schema="ohlcv-1s",
            start=query_start,
            end=query_end,
        )
        new_data = client.timeseries.get_range(
            dataset="GLBX.MDP3",
            symbols=[new_symbol],
            stype_in="raw_symbol",
            schema="ohlcv-1s",
            start=query_start,
            end=query_end,
        )
    except Exception as e:
        print(f"    Download failed: {e}")
        return None

    old_df = old_data.to_df()
    new_df = new_data.to_df()

    if old_df.empty or new_df.empty:
        print(f"    No data: old={len(old_df)}, new={len(new_df)}")
        return None

    # Resample to 1-minute for cleaner matching
    old_1m = old_df.resample("1min").agg({"close": "last"}).dropna()
    new_1m = new_df.resample("1min").agg({"close": "last"}).dropna()

    # Inner join on timestamp
    merged = old_1m.join(new_1m, lsuffix="_old", rsuffix="_new", how="inner")
    if merged.empty:
        print("    No overlapping timestamps")
        return None

    merged["spread"] = merged["close_new"] - merged["close_old"]
    avg_spread = merged["spread"].median()  # Median is more robust than mean

    print(
        f"    Matched {len(merged)} minutes, "
        f"spread: median={avg_spread:.2f}, mean={merged['spread'].mean():.2f}, "
        f"std={merged['spread'].std():.2f}"
    )

    return round(float(avg_spread), 2)


def main():
    parser = argparse.ArgumentParser(description="Compute contract rollover offsets from Databento")
    parser.add_argument(
        "--ticker", choices=["MNQ", "MES"], default=None, help="Single ticker (default: both)"
    )
    parser.add_argument("--dry-run", action="store_true", help="Show cost estimates only")
    args = parser.parse_args()

    api_key = os.environ.get("DATABENTO_API_KEY")
    if not api_key:
        print("ERROR: Set DATABENTO_API_KEY environment variable")
        return

    client = db.Historical(api_key)
    tickers = [args.ticker] if args.ticker else ["MNQ", "MES"]

    print("Computing rollover offsets from Databento contract data\n")
    if args.dry_run:
        print("DRY RUN — showing cost estimates only\n")

    results: list[tuple[str, date, str, str, float]] = []

    for ticker in tickers:
        print(f"=== {ticker} ===")
        for roll_date, exp_month, exp_year in ROLLS:
            old_sym = contract_symbol(ticker, exp_month, exp_year)
            new_sym = get_new_contract(ticker, exp_month, exp_year)
            print(f"\n  {roll_date}: {old_sym} → {new_sym}")

            offset = compute_offset_for_roll(
                client, ticker, roll_date, old_sym, new_sym, args.dry_run
            )

            if offset is not None:
                results.append((ticker, roll_date, old_sym, new_sym, offset))
        print()

    if results and not args.dry_run:
        print("\n" + "=" * 60)
        print("SQL UPDATE statements:")
        print("=" * 60)
        for ticker, roll_date, old_sym, new_sym, offset in results:
            print(
                f"UPDATE contract_rollovers SET offset_points = {offset}, "
                f"notes = '{old_sym}→{new_sym} median spread from Databento' "
                f"WHERE ticker = '{ticker}' AND roll_date = '{roll_date}';"
            )

        print("\n-- Or as a single copy-paste block:")
        print("BEGIN;")
        for ticker, roll_date, old_sym, new_sym, offset in results:
            print(
                f"UPDATE contract_rollovers SET offset_points = {offset}, "
                f"notes = '{old_sym}→{new_sym} median spread from Databento' "
                f"WHERE ticker = '{ticker}' AND roll_date = '{roll_date}';"
            )
        print("COMMIT;")


if __name__ == "__main__":
    main()
