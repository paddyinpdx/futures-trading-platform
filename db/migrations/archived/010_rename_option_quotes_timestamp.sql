-- Migration 010: Rename timestamp to quote_time in option_quotes
-- This distinguishes the quote time from created_at (insertion time)
-- option_quotes has both: quote_time is when the quote occurred, created_at is when we stored it

ALTER TABLE option_quotes RENAME COLUMN "timestamp" TO quote_time;

-- Update indexes
DROP INDEX IF EXISTS idx_quotes_timestamp;
CREATE INDEX idx_quotes_quote_time ON option_quotes (quote_time);

DROP INDEX IF EXISTS idx_option_quotes_unique;
CREATE UNIQUE INDEX idx_option_quotes_unique ON option_quotes (quote_time, symbol);
