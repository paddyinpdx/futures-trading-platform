-- Migration: Add FVGREV alert support fields
--
-- Adds:
-- 1. metadata JSONB to trade_alerts for FVGREV-specific data (cancel_pending_price, zone bounds)
-- 2. cancel_pending_price to trades for pending order invalidation

SET search_path TO public;

-- Add metadata column to trade_alerts
ALTER TABLE trade_alerts ADD COLUMN IF NOT EXISTS metadata JSONB;
COMMENT ON COLUMN trade_alerts.metadata IS 'Alert-specific metadata (FVGREV: cancel_pending_price, zone_low, zone_high)';

-- Add cancel_pending_price to trades for FVGREV pending order invalidation
ALTER TABLE trades ADD COLUMN IF NOT EXISTS cancel_pending_price NUMERIC(10,2);
COMMENT ON COLUMN trades.cancel_pending_price IS 'Price that invalidates pending order (FVGREV extreme)';
