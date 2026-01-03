#!/bin/bash
# Backfill December 2024 with Greeks (IV, Delta, Gamma)

echo "=========================================="
echo "DECEMBER 2024 GREEKS BACKFILL"
echo "=========================================="
echo ""

# December 2024 trading days (excluding weekends and holidays)
DATES=(
    "2024-12-09"
    "2024-12-10"
    "2024-12-11"
    "2024-12-12"
    "2024-12-13"
    "2024-12-16"
    "2024-12-17"
    "2024-12-18"  # Already has some gamma, will be updated
    "2024-12-19"
    "2024-12-20"
    "2024-12-23"
    "2024-12-24"
    "2024-12-26"  # Day after Christmas
    "2024-12-27"
    "2024-12-30"
    "2024-12-31"
)

TOTAL=${#DATES[@]}
SUCCESS=0
FAILED=0

for i in "${!DATES[@]}"; do
    DATE="${DATES[$i]}"
    NUM=$((i + 1))

    echo ""
    echo "----------------------------------------"
    echo "[$NUM/$TOTAL] Processing $DATE..."
    echo "----------------------------------------"

    python download_options_with_greeks.py \
        --ticker SPX \
        --date "$DATE" \
        --strike-min 5800 \
        --strike-max 6300

    if [ $? -eq 0 ]; then
        echo "✓ SUCCESS: $DATE"
        ((SUCCESS++))
    else
        echo "✗ FAILED: $DATE"
        ((FAILED++))
    fi

    # Small delay between days to avoid overwhelming API
    sleep 2
done

echo ""
echo "=========================================="
echo "BACKFILL COMPLETE"
echo "=========================================="
echo "Total days:     $TOTAL"
echo "Success:        $SUCCESS"
echo "Failed:         $FAILED"
echo "=========================================="
