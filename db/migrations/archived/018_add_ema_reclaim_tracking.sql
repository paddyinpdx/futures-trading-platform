-- Migration 018: Add EMA reclaim tracking columns to trades table
--
-- Tracks whether a trade has "reclaimed" the EMA (price moved to favorable side)
-- This prevents false "lost EMA" exits on reversal trades that enter against the trend.
--
-- ema_reclaimed: True once price has held above (calls) or below (puts) the EMA
--                for the configured reclaim_minutes duration
-- ema_reclaim_start: Timestamp when price first crossed to favorable side of EMA
--                    Reset to NULL if price crosses back before reclaim_minutes elapsed

ALTER TABLE trades ADD COLUMN IF NOT EXISTS ema_reclaimed BOOLEAN DEFAULT FALSE;
ALTER TABLE trades ADD COLUMN IF NOT EXISTS ema_reclaim_start TIMESTAMP WITH TIME ZONE;

COMMENT ON COLUMN trades.ema_reclaimed IS 'True once price held on favorable side of EMA for reclaim_minutes';
COMMENT ON COLUMN trades.ema_reclaim_start IS 'When price first crossed to favorable side of EMA (NULL if not yet crossed)';
