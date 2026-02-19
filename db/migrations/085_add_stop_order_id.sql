-- Migration 085: Add stop_order_id column to trades table
-- Phase 3 IBKR integration: track broker-side stop loss orders
SET search_path TO public;

ALTER TABLE trades ADD COLUMN stop_order_id VARCHAR(50);

-- Update comment on entry_order_id to reflect IBKR (was Schwab)
COMMENT ON COLUMN trades.entry_order_id IS '[Entry] IBKR order ID for live entry orders';
COMMENT ON COLUMN trades.stop_order_id IS '[Stop] IBKR order ID for live stop loss orders';
