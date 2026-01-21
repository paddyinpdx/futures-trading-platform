-- Migration: Add approval_required column to trades table
-- Tracks when a pending order was created due to profile auto-trade restrictions
-- Used by frontend to show "Approval Required" badge and orange alert indicator

ALTER TABLE trades ADD COLUMN approval_required BOOLEAN NOT NULL DEFAULT false;

COMMENT ON COLUMN trades.approval_required IS
    'True when pending order was created due to profile auto-trade restrictions';
