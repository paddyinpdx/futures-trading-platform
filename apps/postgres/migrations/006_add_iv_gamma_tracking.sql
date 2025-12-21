-- Add IV and Gamma tracking to trades table
-- Migration 006: Add entry and exit IV and Gamma fields

ALTER TABLE trades
  ADD COLUMN entry_iv NUMERIC(6,3),      -- Entry implied volatility (e.g., 0.250 = 25%)
  ADD COLUMN entry_gamma NUMERIC(8,5),   -- Entry gamma
  ADD COLUMN exit_iv NUMERIC(6,3),       -- Exit implied volatility
  ADD COLUMN exit_gamma NUMERIC(8,5);    -- Exit gamma

-- Add comments for documentation
COMMENT ON COLUMN trades.entry_iv IS 'Implied volatility at trade entry (decimal, e.g., 0.25 = 25%)';
COMMENT ON COLUMN trades.entry_gamma IS 'Gamma at trade entry';
COMMENT ON COLUMN trades.exit_iv IS 'Implied volatility at trade exit (decimal, e.g., 0.25 = 25%)';
COMMENT ON COLUMN trades.exit_gamma IS 'Gamma at trade exit';
