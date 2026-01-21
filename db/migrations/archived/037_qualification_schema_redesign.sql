-- Migration: 037_qualification_schema_redesign.sql
-- Purpose: Part D of qualification simplification plan
-- Changes:
--   1. Rename trade_alert_confidences -> trade_alert_qualifications
--   2. Rename alert_id -> trade_alert_id
--   3. Add backtest_run_id column for run isolation
--   4. Add trade_skip_reason column for tracking blocked trades
--   5. Remove traded column from trade_alerts (derived state on raw data)
--   6. Rename trades.trade_alert_confidence_id -> trade_alert_qualification_id
--   7. Update unique constraint to be per-alert per-run

-- Set search_path for unqualified table names (pg_dump sets it to empty)
SET search_path TO public;

-- ============================================================================
-- Step 1: Drop dependent constraints and indexes
-- ============================================================================

-- Drop FK from trades to trade_alert_confidences
ALTER TABLE trades DROP CONSTRAINT IF EXISTS trades_confidence_id_fkey;

-- Drop the unique constraint on alert_id (will recreate with new logic)
DROP INDEX IF EXISTS trade_alert_confidences_alert_id_unique;

-- Drop indexes that reference old table name
DROP INDEX IF EXISTS idx_trade_alert_confidences_created_at;
DROP INDEX IF EXISTS idx_trade_alert_confidences_qualification_action;
DROP INDEX IF EXISTS idx_trade_alert_confidences_scores;
DROP INDEX IF EXISTS idx_trade_alert_confidences_trace;

-- Drop index on trade_alerts.traded (column being removed)
DROP INDEX IF EXISTS idx_trade_alerts_traded;

-- Drop index on trades.trade_alert_confidence_id
DROP INDEX IF EXISTS idx_trades_confidence_id;

-- ============================================================================
-- Step 2: Rename table and columns
-- ============================================================================

-- Rename the table
ALTER TABLE trade_alert_confidences RENAME TO trade_alert_qualifications;

-- Rename alert_id to trade_alert_id
ALTER TABLE trade_alert_qualifications RENAME COLUMN alert_id TO trade_alert_id;

-- Rename the FK column in trades table
ALTER TABLE trades RENAME COLUMN trade_alert_confidence_id TO trade_alert_qualification_id;

-- ============================================================================
-- Step 3: Add new columns
-- ============================================================================

-- Add backtest_run_id for run isolation
ALTER TABLE trade_alert_qualifications
    ADD COLUMN backtest_run_id UUID REFERENCES backtest_runs(id) ON DELETE CASCADE;

-- Add trade_skip_reason for tracking why qualified alerts didn't trade
ALTER TABLE trade_alert_qualifications
    ADD COLUMN trade_skip_reason VARCHAR(100);

-- Add comments for new columns
COMMENT ON COLUMN trade_alert_qualifications.backtest_run_id IS 'Reference to backtest run that created this qualification (NULL for live trading)';
COMMENT ON COLUMN trade_alert_qualifications.trade_skip_reason IS 'If qualified but blocked from trading (e.g., max_trades_3_reached), stores the reason';

-- ============================================================================
-- Step 4: Remove traded column from trade_alerts
-- ============================================================================

-- Drop the traded column - this was derived state on raw data
ALTER TABLE trade_alerts DROP COLUMN IF EXISTS traded;

-- ============================================================================
-- Step 5: Create new unique constraint
-- ============================================================================

-- New unique constraint: one qualification per alert per backtest run
-- For live trading (backtest_run_id IS NULL), use a nil UUID as placeholder
CREATE UNIQUE INDEX trade_alert_qualifications_alert_run_unique
    ON trade_alert_qualifications (trade_alert_id, COALESCE(backtest_run_id, '00000000-0000-0000-0000-000000000000'));

-- ============================================================================
-- Step 6: Recreate indexes with new names
-- ============================================================================

-- Index on created_at for time-based queries
CREATE INDEX idx_trade_alert_qualifications_created_at
    ON trade_alert_qualifications (created_at DESC);

-- Index on qualification action for filtering
CREATE INDEX idx_trade_alert_qualifications_action
    ON trade_alert_qualifications ((qualification_details ->> 'action'));

-- Index on scores for filtering
CREATE INDEX idx_trade_alert_qualifications_scores
    ON trade_alert_qualifications (raw_score, qualified_score);

-- GIN index on qualification_trace for JSONB queries
CREATE INDEX idx_trade_alert_qualifications_trace
    ON trade_alert_qualifications USING gin (qualification_trace);

-- Index on backtest_run_id for filtering by run
CREATE INDEX idx_trade_alert_qualifications_backtest_run
    ON trade_alert_qualifications (backtest_run_id) WHERE backtest_run_id IS NOT NULL;

-- Index on trade_alert_id for lookups
CREATE INDEX idx_trade_alert_qualifications_trade_alert_id
    ON trade_alert_qualifications (trade_alert_id);

-- Index on trades.trade_alert_qualification_id
CREATE INDEX idx_trades_qualification_id
    ON trades (trade_alert_qualification_id);

-- ============================================================================
-- Step 7: Recreate FK constraints
-- ============================================================================

-- FK from trades to trade_alert_qualifications
ALTER TABLE trades
    ADD CONSTRAINT trades_qualification_id_fkey
    FOREIGN KEY (trade_alert_qualification_id)
    REFERENCES trade_alert_qualifications(id);

-- ============================================================================
-- Step 8: Update table and column comments
-- ============================================================================

COMMENT ON TABLE trade_alert_qualifications IS 'Stores qualification results for trade alerts including raw score, qualified score, and full qualification trace. Each backtest run creates its own qualification records (isolated by backtest_run_id).';

COMMENT ON COLUMN trade_alert_qualifications.trade_alert_id IS 'References trade_alerts table (source alert for this qualification)';

-- Update comment on trades FK column
COMMENT ON COLUMN trades.trade_alert_qualification_id IS '[Identity] FK to trade_alert_qualifications - NULL for manual trades';
