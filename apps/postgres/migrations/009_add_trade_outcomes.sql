-- Migration 009: Add Trade Outcome Tracking
-- Part of Phase 3: Conditions & Signal Qualification Implementation
--
-- Adds comprehensive outcome tracking to trades table for win rate analysis
-- and iterative signal qualification improvements.

-- Add outcome classification
ALTER TABLE trades ADD COLUMN IF NOT EXISTS outcome VARCHAR(20);
COMMENT ON COLUMN trades.outcome IS 'Trade outcome: hit_target, stopped_out, expired, manual_close, breakeven';

-- Add outcome metrics
ALTER TABLE trades ADD COLUMN IF NOT EXISTS outcome_pnl_pct DECIMAL(10,2);
COMMENT ON COLUMN trades.outcome_pnl_pct IS 'Final P&L percentage at trade close';

ALTER TABLE trades ADD COLUMN IF NOT EXISTS outcome_reason TEXT;
COMMENT ON COLUMN trades.outcome_reason IS 'Detailed explanation of why trade closed';

ALTER TABLE trades ADD COLUMN IF NOT EXISTS max_favorable_pnl_pct DECIMAL(10,2);
COMMENT ON COLUMN trades.max_favorable_pnl_pct IS 'Peak P&L percentage achieved during trade (how close to target)';

ALTER TABLE trades ADD COLUMN IF NOT EXISTS max_adverse_pnl_pct DECIMAL(10,2);
COMMENT ON COLUMN trades.max_adverse_pnl_pct IS 'Worst drawdown percentage during trade (how close to stop)';

-- Add entry context for analysis
ALTER TABLE trades ADD COLUMN IF NOT EXISTS entry_conditions_score DECIMAL(5,2);
COMMENT ON COLUMN trades.entry_conditions_score IS 'Market conditions opinion score (1-10) at trade entry';

ALTER TABLE trades ADD COLUMN IF NOT EXISTS entry_time_of_day VARCHAR(20);
COMMENT ON COLUMN trades.entry_time_of_day IS 'Time period classification: opening_hour, doldrums, power_hour, normal, pre_post_market';

ALTER TABLE trades ADD COLUMN IF NOT EXISTS entry_nearest_level_distance DECIMAL(10,2);
COMMENT ON COLUMN trades.entry_nearest_level_distance IS 'Distance in points to nearest support/resistance level at entry';

ALTER TABLE trades ADD COLUMN IF NOT EXISTS entry_gap_context JSONB;
COMMENT ON COLUMN trades.entry_gap_context IS 'Gap information at entry: {exists: bool, direction: str, distance: float, fill_price: float}';

-- Create indexes for analysis queries
CREATE INDEX IF NOT EXISTS idx_trades_outcome ON trades(outcome, closed_at DESC) WHERE outcome IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_trades_conditions_score ON trades(entry_conditions_score DESC) WHERE entry_conditions_score IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_trades_time_of_day ON trades(entry_time_of_day, outcome) WHERE entry_time_of_day IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_trades_level_distance ON trades(entry_nearest_level_distance) WHERE entry_nearest_level_distance IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_trades_gap_context ON trades USING GIN(entry_gap_context) WHERE entry_gap_context IS NOT NULL;

-- Add constraints for valid values (using DO block to handle idempotency)
DO $$
BEGIN
    -- Add outcome constraint if it doesn't exist
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'check_outcome' AND conrelid = 'trades'::regclass
    ) THEN
        ALTER TABLE trades ADD CONSTRAINT check_outcome
            CHECK (outcome IN ('hit_target', 'stopped_out', 'expired', 'manual_close', 'breakeven') OR outcome IS NULL);
    END IF;

    -- Add time of day constraint if it doesn't exist
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'check_entry_time_of_day' AND conrelid = 'trades'::regclass
    ) THEN
        ALTER TABLE trades ADD CONSTRAINT check_entry_time_of_day
            CHECK (entry_time_of_day IN ('opening_hour', 'doldrums', 'power_hour', 'normal', 'pre_post_market') OR entry_time_of_day IS NULL);
    END IF;
END $$;

-- Migration confirmation
DO $$
BEGIN
    RAISE NOTICE 'Migration 009: Trade outcome tracking columns added successfully';
END $$;
