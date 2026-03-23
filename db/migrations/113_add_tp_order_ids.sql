-- Migration 113: Add tp_order_ids column for IBKR limit orders on TP targets
-- Maps IBKR order IDs to target metadata for fill resolution
SET search_path TO public;

ALTER TABLE trades ADD COLUMN tp_order_ids jsonb DEFAULT '{}'::jsonb NOT NULL;
