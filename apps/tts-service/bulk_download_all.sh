#!/bin/bash
#
# Master script to download all historical data from ThetaData
#
# Usage:
#   ./bulk_download_all.sh SPX 2024-12-09
#   ./bulk_download_all.sh SPY 2024-12-09 2024-12-31
#

set -e  # Exit on error

TICKER=$1
START_DATE=$2
END_DATE=${3:-$(date +%Y-%m-%d)}

if [ -z "$TICKER" ] || [ -z "$START_DATE" ]; then
    echo "Usage: $0 <TICKER> <START_DATE> [END_DATE]"
    echo ""
    echo "Examples:"
    echo "  $0 SPX 2024-12-09"
    echo "  $0 SPY 2024-12-09 2024-12-31"
    exit 1
fi

echo "============================================================"
echo "BULK HISTORICAL DATA DOWNLOAD"
echo "============================================================"
echo "Ticker:     $TICKER"
echo "Start Date: $START_DATE"
echo "End Date:   $END_DATE"
echo "============================================================"
echo ""

# Phase 1: Download underlying prices
echo "PHASE 1: Downloading underlying prices..."
echo ""
python download_underlying.py \
    --ticker "$TICKER" \
    --start "$START_DATE" \
    --end "$END_DATE"

if [ $? -ne 0 ]; then
    echo "✗ Phase 1 failed!"
    exit 1
fi

echo ""
echo "✓ Phase 1 complete!"
echo ""

# Phase 2: Analyze strike ranges
echo "PHASE 2: Analyzing strike ranges..."
echo ""
python analyze_strike_ranges.py \
    --ticker "$TICKER" \
    --start "$START_DATE" \
    --end "$END_DATE" \
    --output "/tmp/${TICKER}_download_plan.json"

if [ $? -ne 0 ]; then
    echo "✗ Phase 2 failed!"
    exit 1
fi

echo ""
echo "✓ Phase 2 complete!"
echo ""

# Phase 3: Download options (reading from plan JSON)
echo "PHASE 3: Downloading option chains..."
echo ""
echo "⚠  This phase will take significant time (hours for a full year)."
echo "   You can run individual days manually using:"
echo "   python download_options_bulk.py --ticker $TICKER --date YYYY-MM-DD --strike-min XXX --strike-max YYY"
echo ""
read -p "Continue with automated download? (y/N) " -n 1 -r
echo

if [[ $REPLY =~ ^[Yy]$ ]]; then
    # Parse JSON and download each day
    python3 << EOF
import json
import subprocess
import sys

with open('/tmp/${TICKER}_download_plan.json') as f:
    plan = json.load(f)

total_days = len(plan['daily_ranges'])
print(f"Downloading {total_days} trading days...")
print()

for i, day in enumerate(plan['daily_ranges'], 1):
    print(f"[{i}/{total_days}] {day['date']}...")

    cmd = [
        'python', 'download_options_bulk.py',
        '--ticker', plan['ticker'],
        '--date', day['date'],
        '--strike-min', str(day['strike_min']),
        '--strike-max', str(day['strike_max'])
    ]

    result = subprocess.run(cmd)

    if result.returncode != 0:
        print(f"✗ Failed on {day['date']}")
        sys.exit(1)

    print()

print("✓ All downloads complete!")
EOF

    echo ""
    echo "✓ Phase 3 complete!"
else
    echo ""
    echo "⚠  Skipped Phase 3 (manual download)"
    echo "   Run individual days using commands from Phase 2 output"
fi

echo ""
echo "============================================================"
echo "DOWNLOAD COMPLETE"
echo "============================================================"
echo ""
echo "Next steps:"
echo "  1. Verify data: SELECT COUNT(*) FROM option_quotes WHERE ticker = '$TICKER';"
echo "  2. Check coverage: SELECT DISTINCT DATE(timestamp) FROM option_quotes WHERE ticker = '$TICKER';"
echo "  3. Ready for backtesting!"
echo ""
