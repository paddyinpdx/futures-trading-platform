-- Migration: Drop price_snapshots table
-- Reason: Replaced by using live Schwab API prices and option_quotes.underlying_price
-- Date: 2025-12-22

-- Drop the price_snapshots table (no longer needed)
DROP TABLE IF EXISTS price_snapshots;
