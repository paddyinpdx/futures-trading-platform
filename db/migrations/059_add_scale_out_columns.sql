-- Migration 059: Add scale-out tracking columns to trades table
-- Tracks remaining quantity and runner breakeven state

-- Add columns with defaults that reference quantity
-- Note: DEFAULT cannot reference another column, so we use a two-step approach
ALTER TABLE trades
ADD COLUMN remaining_quantity integer,
ADD COLUMN initial_quantity integer,
ADD COLUMN runner_breakeven_triggered boolean DEFAULT false NOT NULL;

-- Initialize existing trades: remaining = initial = quantity
UPDATE trades SET
    remaining_quantity = quantity,
    initial_quantity = quantity
WHERE remaining_quantity IS NULL;

-- Make columns NOT NULL after initialization
ALTER TABLE trades ALTER COLUMN remaining_quantity SET NOT NULL;
ALTER TABLE trades ALTER COLUMN initial_quantity SET NOT NULL;

-- Set default for new inserts (will be overwritten by app logic, but prevents NOT NULL violations in tests)
ALTER TABLE trades ALTER COLUMN remaining_quantity SET DEFAULT 1;
ALTER TABLE trades ALTER COLUMN initial_quantity SET DEFAULT 1;

-- Add constraint to ensure remaining <= initial
ALTER TABLE trades ADD CONSTRAINT check_remaining_quantity
    CHECK (remaining_quantity >= 0 AND remaining_quantity <= initial_quantity);

-- Comments for documentation
COMMENT ON COLUMN trades.remaining_quantity IS 'Contracts still open (decreases with each partial exit)';
COMMENT ON COLUMN trades.initial_quantity IS 'Original number of contracts at trade open (immutable)';
COMMENT ON COLUMN trades.runner_breakeven_triggered IS 'True once runner BE is triggered (remaining contracts have stop at entry)';
