# ThetaData Bulk Download System

Scripts for downloading historical SPX/SPY underlying and options data from ThetaData.

## Overview

**Three-phase approach for efficient data download:**

1. **Download Underlying Prices** - Small, fast (~10 MB for 1 year)
2. **Analyze Strike Ranges** - Determine optimal option strike ranges
3. **Download Options** - Download only needed strikes (~1-2 GB for 1 year)

This approach minimizes API calls and storage by only downloading strikes that were actually relevant.

---

## Prerequisites

### 1. ThetaData Subscription & Terminal

- Active ThetaData subscription
- Theta Terminal running in Docker (`theta-terminal` container on port 25510)
- Verify terminal is accessible:
  ```bash
  curl http://localhost:25510/v2/system/mdds-status
  ```

### 2. Database Access

- PostgreSQL running with `price_snapshots` and `option_quotes` tables
- Database accessible from tts-service container

---

## Quick Start (Automated)

### One-Command Download

```bash
# Enter tts-service container
docker exec -it keryx-tts bash

# Download all data for SPX since Dec 9, 2024
./bulk_download_all.sh SPX 2024-12-09

# Download SPY for specific date range
./bulk_download_all.sh SPY 2024-12-09 2024-12-31
```

This will:
1. Download underlying prices
2. Analyze and show strike ranges
3. Prompt before downloading options (can skip for manual control)

---

## Manual Control (Step-by-Step)

### Phase 1: Download Underlying Prices

```bash
# SPX underlying prices (1-minute bars)
python download_underlying.py --ticker SPX --start 2024-12-09

# SPY underlying prices
python download_underlying.py --ticker SPY --start 2024-12-09

# Custom date range
python download_underlying.py --ticker SPX --start 2024-12-09 --end 2024-12-31
```

**Output:**
- Inserts into `price_snapshots` table
- ~10 MB for 1 year per ticker
- Takes ~5-10 minutes

### Phase 2: Analyze Strike Ranges

```bash
# Analyze SPX prices to determine strike ranges
python analyze_strike_ranges.py --ticker SPX --start 2024-12-09

# Analyze SPY with custom buffer
python analyze_strike_ranges.py --ticker SPY --start 2024-12-09 --buffer 25

# Save download plan to JSON
python analyze_strike_ranges.py --ticker SPX --start 2024-12-09 --output spx_plan.json
```

**Output:**
- Shows daily price ranges
- Calculates optimal strike ranges for each day
- Prints download commands
- Estimates total data size

**Example output:**
```
2024-12-09:  6000.00 - 6050.00  →  Strikes   5800 -   6250  (91 strikes, 390 bars)
2024-12-10:  6020.00 - 6080.00  →  Strikes   5820 -   6280  (93 strikes, 390 bars)
...

DOWNLOAD PLAN SUMMARY
====================================
Ticker:         SPX
Trading days:   15
Total strikes:  1,350
Estimated size: ~105 MB
====================================
```

### Phase 3: Download Options

**Option 3A: Download one day at a time**

```bash
# Download SPX options for Dec 9, 2024
python download_options_bulk.py \
  --ticker SPX \
  --date 2024-12-09 \
  --strike-min 5800 \
  --strike-max 6250

# Download SPY options
python download_options_bulk.py \
  --ticker SPY \
  --date 2024-12-09 \
  --strike-min 580 \
  --strike-max 620
```

**Option 3B: Loop through all days from Phase 2**

```bash
# Copy download commands from Phase 2 output into a script
# Or parse the JSON plan file and loop
```

**Output:**
- Inserts into `option_quotes` table
- ~7 MB per trading day (SPX + SPY)
- Takes ~10-20 minutes per day (API rate limits)

---

## Data Verification

### Check Underlying Prices

```sql
-- Count price snapshots
SELECT ticker, COUNT(*), MIN(timestamp), MAX(timestamp)
FROM price_snapshots
GROUP BY ticker;

-- Daily coverage
SELECT ticker, DATE(timestamp) as date, COUNT(*) as bars
FROM price_snapshots
GROUP BY ticker, DATE(timestamp)
ORDER BY ticker, date;
```

### Check Option Quotes

```sql
-- Count option quotes by ticker
SELECT ticker, COUNT(*), MIN(timestamp), MAX(timestamp)
FROM option_quotes
GROUP BY ticker;

-- Coverage by date
SELECT
    ticker,
    DATE(timestamp) as date,
    COUNT(DISTINCT symbol) as contracts,
    COUNT(*) as total_quotes
FROM option_quotes
GROUP BY ticker, DATE(timestamp)
ORDER BY ticker, date;

-- Check specific strike range
SELECT DISTINCT strike, option_type
FROM option_quotes
WHERE ticker = 'SPX'
  AND DATE(timestamp) = '2024-12-09'
ORDER BY strike, option_type;
```

---

## Data Requirements for Backtesting

### Minimum Requirements

To backtest a date range, you need:
1. ✅ Underlying prices for that range (Phase 1)
2. ✅ Option quotes for that range (Phase 3)
3. ✅ TradingView signals ingested (via CSV ingestion)

### Coverage Example

If you want to backtest Dec 9-20, 2024:
```bash
# 1. Download SPX data
./bulk_download_all.sh SPX 2024-12-09 2024-12-20

# 2. Download SPY data
./bulk_download_all.sh SPY 2024-12-09 2024-12-20

# 3. Verify coverage
SELECT DISTINCT DATE(timestamp)
FROM option_quotes
WHERE DATE(timestamp) BETWEEN '2024-12-09' AND '2024-12-20'
ORDER BY DATE(timestamp);
```

---

## Cost Optimization

### After Download: Cancel Subscription

Once you've downloaded all historical data you need:

1. **Verify data completeness** (see queries above)
2. **Test backtesting** on a few days
3. **Cancel ThetaData subscription** 💸
4. **Keep Theta Terminal** for offline use (cached data)

### Incremental Updates

To add more recent dates later:
```bash
# Just download new date range
python download_underlying.py --ticker SPX --start 2024-12-21
python analyze_strike_ranges.py --ticker SPX --start 2024-12-21
# ... then download options for new dates
```

---

## Troubleshooting

### Connection Errors

**Error:** `Connection refused to theta-terminal:25510`

**Fix:**
```bash
# Check if Theta Terminal is running
docker ps | grep theta

# Check logs
docker logs keryx-theta

# Restart if needed
docker-compose restart theta-terminal
```

### Missing Data

**Error:** No price data found in Phase 2

**Fix:**
```bash
# Verify Phase 1 completed successfully
docker exec keryx-postgres psql -U keryx -d keryx -c \
  "SELECT COUNT(*) FROM price_snapshots WHERE ticker = 'SPX';"

# Re-run Phase 1 if needed
python download_underlying.py --ticker SPX --start 2024-12-09
```

### API Rate Limits

**Symptom:** Downloads are very slow or timing out

**Fix:**
- ThetaData has rate limits (~100 requests/minute)
- Scripts include small delays (0.1s per contract)
- For large downloads, run overnight or in batches

### Database Conflicts

**Error:** Duplicate key violations

**Fix:**
- Scripts use `ON CONFLICT DO UPDATE` for idempotent inserts
- Safe to re-run if a download is interrupted
- Existing data will be updated, not duplicated

---

## Storage Estimates

### Per Ticker, Per Year (1-minute data)

| Data Type | Size | Rows |
|-----------|------|------|
| Underlying prices | ~5 MB | ~98,000 |
| Option quotes (ATM±range) | ~1 GB | ~7.8M |
| **Total per ticker** | **~1 GB** | **~7.9M** |

### Both SPX + SPY

- **Underlying:** ~10 MB
- **Options:** ~2 GB
- **Total:** ~2 GB per year

**Storage is cheap!** Even 2 years of data = ~4 GB (trivial for modern drives)

---

## Next Steps

After downloading data:

1. ✅ Verify coverage (SQL queries above)
2. ✅ Test Simulator on a single day
3. ✅ Run Backtester on date range
4. 💸 **Cancel ThetaData subscription** (optional)
5. 📊 Analyze backtest results and optimize strategy!

---

## Scripts Reference

| Script | Purpose | Phase |
|--------|---------|-------|
| `bulk_download_all.sh` | One-command orchestrator | All |
| `download_underlying.py` | Download SPX/SPY prices | 1 |
| `analyze_strike_ranges.py` | Analyze price ranges | 2 |
| `download_options_bulk.py` | Download option chains | 3 |

All scripts support `--help` for detailed usage.
