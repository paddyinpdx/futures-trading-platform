#!/bin/bash
# Backfill October and November 2025 with Greeks (IV, Delta, Gamma)

echo "=========================================="
echo "OCTOBER & NOVEMBER 2025 GREEKS BACKFILL"
echo "=========================================="
echo ""

# October 2025 trading days (23 days)
OCT_DATES=(
    "2025-10-01" "2025-10-02" "2025-10-03"
    "2025-10-06" "2025-10-07" "2025-10-08" "2025-10-09" "2025-10-10"
    "2025-10-13" "2025-10-14" "2025-10-15" "2025-10-16" "2025-10-17"
    "2025-10-20" "2025-10-21" "2025-10-22" "2025-10-23" "2025-10-24"
    "2025-10-27" "2025-10-28" "2025-10-29" "2025-10-30" "2025-10-31"
)

# November 2025 trading days (19 days)
NOV_DATES=(
    "2025-11-03" "2025-11-04" "2025-11-05" "2025-11-06" "2025-11-07"
    "2025-11-10" "2025-11-11" "2025-11-12" "2025-11-13" "2025-11-14"
    "2025-11-17" "2025-11-18" "2025-11-19" "2025-11-20" "2025-11-21"
    "2025-11-24" "2025-11-25" "2025-11-26"
    # Nov 27 (Thanksgiving) - market closed
    "2025-11-28"  # Black Friday - half day
)

# Combine all dates
DATES=("${OCT_DATES[@]}" "${NOV_DATES[@]}")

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
        --strike-min 5400 \
        --strike-max 6300

    if [ $? -eq 0 ]; then
        echo "✓ SUCCESS: $DATE"
        ((SUCCESS++))
    else
        echo "✗ FAILED: $DATE"
        ((FAILED++))
    fi

    # Small delay between days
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
