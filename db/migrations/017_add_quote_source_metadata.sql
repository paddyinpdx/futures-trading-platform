-- Migration: Add quote source metadata columns to trades table
--
-- These JSONB columns store metadata about where price/Greeks data came from:
-- - source: "schwab", "db", "thetadata", "calculated"
-- - source_timestamp: when the quote was captured
-- - greeks_source: "live", "stored", "estimated"
-- - iv_source: "market", "stored", "estimated", "default"
-- - fallback_chain: array of {source, status, reason} showing waterfall attempts

-- Add JSONB column for entry quote source metadata
ALTER TABLE trades ADD COLUMN IF NOT EXISTS entry_quote_source JSONB;

-- Add JSONB column for exit quote source metadata
ALTER TABLE trades ADD COLUMN IF NOT EXISTS exit_quote_source JSONB;

-- Add comments for documentation
COMMENT ON COLUMN trades.entry_quote_source IS 'Metadata about entry quote source (price, Greeks, IV sources and fallback chain)';
COMMENT ON COLUMN trades.exit_quote_source IS 'Metadata about exit quote source (price, Greeks, IV sources and fallback chain)';
