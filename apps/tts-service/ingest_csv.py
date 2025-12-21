#!/usr/bin/env python3
"""
CSV Signal Ingester for Keryx

Ingests historical TradingView indicator signals from CSV files into the database.
Supports indicator versioning and settings tracking for Simulator and Backtester features.

Usage:
    python ingest_csv.py --file reversals_2024-12.csv --indicator reversals
    python ingest_csv.py --file kdli_levels.csv --indicator levels --dry-run
"""

import argparse
import asyncio
import csv
import json
import sys
from datetime import datetime
from decimal import Decimal
from typing import Dict, List, Optional
import asyncpg
from logger import log_info, log_warning, log_error


class CSVIngester:
    """Ingests TradingView CSV signals into Keryx database"""

    def __init__(self, db_pool: asyncpg.Pool, indicator_type: str, verbose: bool = False):
        self.db = db_pool
        self.indicator_type = indicator_type
        self.verbose = verbose
        self.indicator_version = None
        self.indicator_settings = {}
        self.stats = {
            'total_rows': 0,
            'inserted': 0,
            'duplicates': 0,
            'errors': 0,
            'error_messages': []
        }

    async def ingest_file(self, file_path: str, dry_run: bool = False):
        """Main ingestion logic"""
        print(f"\nParsing CSV: {file_path}")

        # Read CSV file
        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                reader = csv.DictReader(f)
                rows = list(reader)
        except FileNotFoundError:
            print(f"✗ Error: File not found: {file_path}")
            sys.exit(1)
        except Exception as e:
            print(f"✗ Error reading file: {e}")
            sys.exit(1)

        if not rows:
            print("✗ Error: CSV file is empty")
            sys.exit(1)

        self.stats['total_rows'] = len(rows)

        # Parse SETTINGS row (first data row)
        try:
            self._parse_settings(rows[0])
        except ValueError as e:
            print(f"✗ Error parsing SETTINGS row: {e}")
            sys.exit(1)

        # Skip header row (second data row contains column names)
        if len(rows) < 2:
            print("✗ Error: CSV must have at least SETTINGS row and header row")
            sys.exit(1)

        # Check if second row is header
        if "time,ticker" in rows[1]['Message']:
            signal_rows = rows[2:]
            if self.verbose:
                print(f"✓ Skipped header row")
        else:
            signal_rows = rows[1:]

        # Validate all signal rows
        validated_signals = []
        for i, row in enumerate(signal_rows, start=3):  # Row 3 in file
            try:
                signal = self._parse_signal_row(row)
                validated_signals.append(signal)
            except ValueError as e:
                error_msg = f"Row {i}: {e}"
                self.stats['errors'] += 1
                self.stats['error_messages'].append(error_msg)
                if self.verbose:
                    print(f"✗ Validation error: {error_msg}")

        print(f"✓ Validated {len(validated_signals)} signal rows")

        if validated_signals:
            date_min = min(s['timestamp'] for s in validated_signals)
            date_max = max(s['timestamp'] for s in validated_signals)
            print(f"✓ Date range: {date_min.date()} to {date_max.date()}")
        else:
            print("⚠ No valid signals to ingest")
            return

        # Insert into database
        if not dry_run:
            print("Inserting into alerts table...")
            await self._insert_signals(validated_signals)
        else:
            print("✓ Dry run complete (no data inserted)")

        # Report stats
        self._print_stats()

    def _parse_settings(self, row: Dict[str, str]):
        """Extract version and settings from SETTINGS row"""
        message = row['Message']

        if not message.startswith('SETTINGS:'):
            raise ValueError("First data row must start with 'SETTINGS:' (check indicator CSV logging)")

        # Parse "SETTINGS: key=value,key=value,..."
        settings_str = message.replace('SETTINGS:', '').strip()

        if not settings_str:
            raise ValueError("SETTINGS row is empty")

        pairs = settings_str.split(',')

        for pair in pairs:
            if '=' not in pair:
                continue

            key, value = pair.split('=', 1)
            key = key.strip()
            value = value.strip()

            if key == 'version':
                self.indicator_version = value
            else:
                # Try to parse as number
                try:
                    if '.' in value:
                        self.indicator_settings[key] = float(value)
                    else:
                        self.indicator_settings[key] = int(value)
                except ValueError:
                    # Keep as string
                    self.indicator_settings[key] = value

        if not self.indicator_version:
            raise ValueError("SETTINGS row must include 'version=...'")

        print(f"✓ Detected indicator: {self.indicator_type}")
        print(f"✓ Found SETTINGS row: version={self.indicator_version}")
        print(f"✓ Parsed settings: {json.dumps(self.indicator_settings, indent=2)}")

    def _parse_signal_row(self, row: Dict[str, str]) -> Dict:
        """Parse a signal row into database fields"""
        # Get timestamp from Date column
        try:
            timestamp = datetime.fromisoformat(row['Date'])
        except (KeyError, ValueError) as e:
            raise ValueError(f"Invalid or missing Date field: {e}")

        # Parse Message field as CSV
        message = row.get('Message', '').strip()
        if not message:
            raise ValueError("Empty Message field")

        # Message format: "HH:MM,ticker,direction,price,confidence,signal_type"
        parts = [p.strip() for p in message.split(',')]

        if len(parts) < 6:
            raise ValueError(f"Invalid message format (expected 6+ fields, got {len(parts)}): {message}")

        # Extract fields (skip parts[0] which is HH:MM)
        try:
            ticker = parts[1]
            direction = parts[2]
            price = Decimal(parts[3])
            confidence = int(parts[4])
            signal_type = ','.join(parts[5:])  # Join in case signal type contains commas
        except (IndexError, ValueError, decimal.InvalidOperation) as e:
            raise ValueError(f"Failed to parse signal fields: {e}")

        # Validation
        if direction not in ['bullish', 'bearish']:
            raise ValueError(f"Invalid direction '{direction}' (must be 'bullish' or 'bearish')")

        if confidence < 0 or confidence > 100:
            raise ValueError(f"Invalid confidence {confidence} (must be 0-100)")

        if price <= 0:
            raise ValueError(f"Invalid price {price} (must be > 0)")

        return {
            'timestamp': timestamp,
            'ticker': ticker,
            'direction': direction,
            'price': price,
            'confidence': confidence,
            'message': signal_type,
            'source': self.indicator_type,
            'alert_type': 'signal'
        }

    async def _insert_signals(self, signals: List[Dict]):
        """Insert signals into alerts table"""
        for signal in signals:
            try:
                # Attempt insert
                result = await self.db.execute("""
                    INSERT INTO alerts (
                        timestamp, ticker, direction, price, confidence,
                        message, source, alert_type,
                        indicator_version, indicator_settings
                    )
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
                    ON CONFLICT (timestamp, ticker, indicator_version, md5(indicator_settings::text))
                    DO NOTHING
                """,
                    signal['timestamp'],
                    signal['ticker'],
                    signal['direction'],
                    signal['price'],
                    signal['confidence'],
                    signal['message'],
                    signal['source'],
                    signal['alert_type'],
                    self.indicator_version,
                    json.dumps(self.indicator_settings)
                )

                # Check if row was inserted (result is "INSERT 0 1" for success, "INSERT 0 0" for conflict)
                if 'INSERT 0 1' in result:
                    self.stats['inserted'] += 1
                else:
                    self.stats['duplicates'] += 1

            except Exception as e:
                error_msg = f"Error inserting signal at {signal['timestamp']}: {e}"
                self.stats['errors'] += 1
                self.stats['error_messages'].append(error_msg)
                if self.verbose:
                    print(f"✗ {error_msg}")

    def _print_stats(self):
        """Print final statistics"""
        print(f"\n{'='*60}")
        print("INGESTION SUMMARY")
        print(f"{'='*60}")
        print(f"Total rows processed:  {self.stats['total_rows']}")
        print(f"✓ Inserted:            {self.stats['inserted']} new records")

        if self.stats['duplicates'] > 0:
            print(f"⚠ Skipped:             {self.stats['duplicates']} duplicates (same version + settings)")

        if self.stats['errors'] > 0:
            print(f"✗ Errors:              {self.stats['errors']}")
            if not self.verbose and self.stats['error_messages']:
                print("\nFirst 5 errors:")
                for msg in self.stats['error_messages'][:5]:
                    print(f"  - {msg}")
                if len(self.stats['error_messages']) > 5:
                    print(f"  ... and {len(self.stats['error_messages']) - 5} more (use --verbose to see all)")

        print(f"{'='*60}\n")

        if self.stats['errors'] == 0:
            print("✓ Done.\n")
        else:
            print("⚠ Completed with errors.\n")


async def main():
    parser = argparse.ArgumentParser(
        description="Ingest TradingView CSV signals into Keryx database",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python ingest_csv.py --file reversals_2024-12.csv --indicator reversals
  python ingest_csv.py --file kdli_levels.csv --indicator levels --dry-run
  python ingest_csv.py --file signals.csv --indicator reversals --verbose
        """
    )

    parser.add_argument('--file', required=True, help='Path to CSV file from TradingView')
    parser.add_argument('--indicator', required=True,
                       choices=['reversals', 'levels', 'zones'],
                       help='Indicator type (determines source field)')
    parser.add_argument('--db-url',
                       default='postgresql://keryx:keryx_dev@postgres:5432/keryx',
                       help='Database URL (default: docker internal)')
    parser.add_argument('--dry-run', action='store_true',
                       help='Parse and validate without inserting into database')
    parser.add_argument('--verbose', action='store_true',
                       help='Show detailed logging (all errors)')

    args = parser.parse_args()

    # Connect to database
    try:
        db_pool = await asyncpg.create_pool(
            args.db_url,
            min_size=1,
            max_size=5,
            command_timeout=60
        )
    except Exception as e:
        print(f"✗ Error connecting to database: {e}")
        print(f"\nMake sure the database is accessible at: {args.db_url}")
        sys.exit(1)

    try:
        ingester = CSVIngester(db_pool, args.indicator, args.verbose)
        await ingester.ingest_file(args.file, args.dry_run)
    finally:
        await db_pool.close()


if __name__ == '__main__':
    asyncio.run(main())
