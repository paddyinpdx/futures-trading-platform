#!/usr/bin/env python3
"""
CSV Signal Ingester for Keryx

Ingests historical TradingView indicator signals from CSV files into the database.
Supports indicator versioning and settings tracking for Simulator and Backtester features.

Usage:
    python ingest_csv.py --file pine-logs-PB_Reversals_72611.csv
    python ingest_csv.py --file pine-logs-KDLI_12345.csv --dry-run

The indicator type is automatically detected from the TradingView filename pattern.
"""

import argparse
import asyncio
import csv
import decimal
import json
import os
import re
import sys
from datetime import datetime
from decimal import Decimal
from typing import Dict, List, Optional
import asyncpg
from logger import log_info, log_warning, log_error


def detect_indicator_from_filename(filename: str) -> str:
    """
    Detect indicator type from TradingView Pine Logs filename.

    TradingView names files: pine-logs-{INDICATOR_NAME}_{ID}.csv
    Examples:
        - pine-logs-PB Reversals_72611.csv -> "reversals"
        - pine-logs-KDLI_12345.csv -> "levels"
        - pine-logs-My Custom Indicator_99999.csv -> "my_custom_indicator"
    """
    # Get basename without path
    base = os.path.basename(filename)

    # Match pattern: pine-logs-{NAME}_{DIGITS}.csv
    match = re.match(r'pine-logs-(.+?)_\d+\.csv', base, re.IGNORECASE)

    if not match:
        raise ValueError(
            f"Filename doesn't match TradingView pattern 'pine-logs-NAME_ID.csv': {base}\n"
            "Expected format: pine-logs-PB Reversals_72611.csv"
        )

    indicator_name = match.group(1).strip()

    # Map common indicator names to normalized types
    name_lower = indicator_name.lower()

    # Mapping of common names to canonical types
    if 'reversal' in name_lower or name_lower.startswith('pb '):
        return 'reversals'
    elif 'kdli' in name_lower or 'level' in name_lower:
        return 'levels'
    elif 'mpkl' in name_lower or 'zone' in name_lower or 'fvg' in name_lower:
        return 'zones'
    else:
        # Default: normalize to lowercase, replace spaces with underscores
        normalized = re.sub(r'[^\w\s]', '', name_lower)  # Remove special chars
        normalized = re.sub(r'\s+', '_', normalized)      # Spaces to underscores
        return normalized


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

        # Verify database schema if verbose
        if self.verbose:
            print("\n--- DATABASE SCHEMA CHECK ---")
            indexes = await self.db.fetch("""
                SELECT indexname, indexdef
                FROM pg_indexes
                WHERE tablename = 'alerts'
                AND indexname LIKE '%csv_dedup%'
            """)
            if indexes:
                for idx in indexes:
                    print(f"✓ Found index: {idx['indexname']}")
                    print(f"  Definition: {idx['indexdef']}")
            else:
                print("⚠ WARNING: No csv_dedup index found!")
            print()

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

        # Check for version conflict before processing signals
        if await self._check_version_conflict():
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

    async def _check_version_conflict(self) -> bool:
        """
        Check if this indicator version already exists in the database.
        Returns True if conflict found, False otherwise.
        """
        existing = await self.db.fetchrow("""
            SELECT COUNT(*) as count, MIN(timestamp) as first_signal, MAX(timestamp) as last_signal
            FROM alerts
            WHERE source = $1
            AND indicator_version = $2
        """, self.indicator_type, self.indicator_version)

        if existing and existing['count'] > 0:
            print(f"\n{'='*60}")
            print(f"⚠ VERSION CONFLICT DETECTED")
            print(f"{'='*60}")
            print(f"✗ Error: Indicator '{self.indicator_type}' version '{self.indicator_version}' already exists in database")
            print(f"✗ Found {existing['count']} existing records")
            print(f"✗ Date range: {existing['first_signal']} to {existing['last_signal']}")
            print(f"\n{'='*60}")
            print(f"TO FIX THIS:")
            print(f"{'='*60}")
            print(f"1. Open your indicator in TradingView")
            print(f"2. Update the 'Indicator Version' input field")
            print(f"   (e.g., change 'v1.0' to 'v1.1' or 'v2.0')")
            print(f"3. Re-download the Pine Logs CSV")
            print(f"4. Run this import script again with the new CSV")
            print(f"\nWhy? Version tracking ensures you can compare different")
            print(f"indicator configurations in backtests. Each time you change")
            print(f"settings, you must bump the version number.")
            print(f"{'='*60}\n")
            return True

        return False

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

        # Message format: "ticker,direction,price,confidence,signal_type"
        # Note: TradingView's Pine Logs provide timestamp in Date column, not in message
        parts = [p.strip() for p in message.split(',')]

        if len(parts) < 5:
            raise ValueError(f"Invalid message format (expected 5+ fields, got {len(parts)}): {message}")

        # Extract fields
        try:
            ticker = parts[0]
            direction = parts[1]
            price = Decimal(parts[2])
            confidence = int(parts[3])
            signal_type = ','.join(parts[4:])  # Join in case signal type contains commas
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
        for i, signal in enumerate(signals):
            try:
                if self.verbose and i < 3:  # Log first 3 signals in detail
                    print(f"\n--- DEBUG: Signal {i+1} ---")
                    print(f"timestamp: {signal['timestamp']} (type: {type(signal['timestamp'])})")
                    print(f"ticker: {signal['ticker']}")
                    print(f"direction: {signal['direction']}")
                    print(f"price: {signal['price']}")
                    print(f"confidence: {signal['confidence']}")
                    print(f"indicator_version: {self.indicator_version}")
                    print(f"indicator_settings: {json.dumps(self.indicator_settings)[:100]}...")

                # Attempt insert
                result = await self.db.execute("""
                    INSERT INTO alerts (
                        timestamp, ticker, direction, price, confidence,
                        message, source, alert_type,
                        indicator_version, indicator_settings
                    )
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
                    ON CONFLICT (timestamp, ticker, indicator_version)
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
                    if self.verbose and i < 3:
                        print(f"✓ Inserted successfully")
                else:
                    self.stats['duplicates'] += 1
                    if self.verbose and i < 3:
                        print(f"⚠ Skipped as duplicate")

            except Exception as e:
                error_msg = f"Error inserting signal at {signal['timestamp']}: {e}"
                self.stats['errors'] += 1
                self.stats['error_messages'].append(error_msg)

                if self.verbose:
                    import traceback
                    print(f"\n✗ DETAILED ERROR for signal at {signal['timestamp']}:")
                    print(f"   Exception type: {type(e).__name__}")
                    print(f"   Exception message: {str(e)}")
                    print(f"   Signal data: {signal}")
                    print(f"   Traceback:")
                    traceback.print_exc()
                    print()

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
  # Auto-detect indicator from TradingView filename
  python ingest_csv.py --file pine-logs-PB_Reversals_72611.csv
  python ingest_csv.py --file pine-logs-KDLI_12345.csv --dry-run

  # Override indicator type (optional)
  python ingest_csv.py --file custom_signals.csv --indicator reversals
  python ingest_csv.py --file my_file.csv --indicator levels --verbose

Filename Detection:
  TradingView names downloaded Pine Logs as: pine-logs-{INDICATOR_NAME}_{ID}.csv
  The script automatically detects the indicator type from this pattern.

  Common mappings:
    - "PB Reversals" -> reversals
    - "KDLI" -> levels
    - "MPKL" -> zones
        """
    )

    parser.add_argument('--file', required=True, help='Path to CSV file from TradingView')
    parser.add_argument('--indicator',
                       choices=['reversals', 'levels', 'zones'],
                       help='Override indicator type (auto-detected from filename if not provided)')
    parser.add_argument('--db-url',
                       default='postgresql://keryx:keryx_dev@postgres:5432/keryx',
                       help='Database URL (default: docker internal)')
    parser.add_argument('--dry-run', action='store_true',
                       help='Parse and validate without inserting into database')
    parser.add_argument('--verbose', action='store_true',
                       help='Show detailed logging (all errors)')

    args = parser.parse_args()

    # Detect indicator type from filename if not provided
    if args.indicator:
        indicator_type = args.indicator
        print(f"Using indicator type: {indicator_type} (from --indicator flag)")
    else:
        try:
            indicator_type = detect_indicator_from_filename(args.file)
            print(f"✓ Auto-detected indicator type: {indicator_type}")
        except ValueError as e:
            print(f"✗ {e}")
            print("\nPlease either:")
            print("  1. Use TradingView's default filename (pine-logs-NAME_ID.csv), OR")
            print("  2. Specify --indicator manually (e.g., --indicator reversals)")
            sys.exit(1)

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
        ingester = CSVIngester(db_pool, indicator_type, args.verbose)
        await ingester.ingest_file(args.file, args.dry_run)
    finally:
        await db_pool.close()


if __name__ == '__main__':
    asyncio.run(main())
