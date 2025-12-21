-- Migration: Add support for bulk historical data downloads
-- Description: Adds unique constraints for idempotent inserts and missing columns

-- ============================================================================
-- price_snapshots: Add unique constraint for idempotent inserts
-- ============================================================================

-- Create unique constraint on (timestamp, ticker)
-- This allows ON CONFLICT DO NOTHING in download scripts
CREATE UNIQUE INDEX IF NOT EXISTS idx_price_snapshots_unique
ON price_snapshots (timestamp, ticker);

-- ============================================================================
-- option_quotes: Add missing columns and unique constraint
-- ============================================================================

-- Add ticker column (for easier querying by underlying)
ALTER TABLE option_quotes
  ADD COLUMN IF NOT EXISTS ticker VARCHAR(20);

-- Backfill ticker from symbol (SPXW -> SPX, SPY -> SPY)
UPDATE option_quotes
SET ticker = CASE
    WHEN symbol LIKE 'SPXW%' THEN 'SPX'
    WHEN symbol LIKE 'SPY%' THEN 'SPY'
    ELSE NULL
END
WHERE ticker IS NULL;

-- Add volume column
ALTER TABLE option_quotes
  ADD COLUMN IF NOT EXISTS volume INT;

-- Add source column (track where data came from)
ALTER TABLE option_quotes
  ADD COLUMN IF NOT EXISTS source VARCHAR(20) DEFAULT 'schwab';

-- Create unique constraint on (timestamp, symbol)
-- This allows ON CONFLICT DO UPDATE in download scripts
CREATE UNIQUE INDEX IF NOT EXISTS idx_option_quotes_unique
ON option_quotes (timestamp, symbol);

-- ============================================================================
-- Additional indexes for bulk download queries
-- ============================================================================

-- Index for querying by ticker and date (used by analyze_strike_ranges.py)
-- Note: Using CAST instead of DATE() function for immutability
CREATE INDEX IF NOT EXISTS idx_price_snapshots_ticker_date
ON price_snapshots (ticker, (timestamp::date));

-- Index for querying option quotes by ticker and date
CREATE INDEX IF NOT EXISTS idx_option_quotes_ticker_date
ON option_quotes (ticker, (timestamp::date))
WHERE ticker IS NOT NULL;

-- ============================================================================
-- Comments
-- ============================================================================

COMMENT ON INDEX idx_price_snapshots_unique IS 'Unique constraint for idempotent bulk downloads';
COMMENT ON INDEX idx_option_quotes_unique IS 'Unique constraint for idempotent bulk downloads';
COMMENT ON COLUMN option_quotes.ticker IS 'Underlying ticker (SPX or SPY) for easier filtering';
COMMENT ON COLUMN option_quotes.volume IS 'Option contract volume';
COMMENT ON COLUMN option_quotes.source IS 'Data source (schwab, thetadata, or simulated)';
