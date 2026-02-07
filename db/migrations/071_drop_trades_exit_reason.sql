-- Migration: Drop trades.exit_reason column
-- Use new status values ('cancelled', 'expired', 'invalidated') instead of
-- overloading status='closed' + exit_reason for cancelled pending orders.

SET search_path TO public;

-- 1. Expand status column to fit 'invalidated' (11 chars > varchar(10))
ALTER TABLE trades ALTER COLUMN status TYPE character varying(15);

-- 2. Add new status values to the CHECK constraint
ALTER TABLE trades DROP CONSTRAINT trades_status_check;
ALTER TABLE trades ADD CONSTRAINT trades_status_check
  CHECK (status IN ('open', 'closed', 'pending', 'cancelled', 'expired', 'invalidated'));

-- 2. Migrate existing cancelled pending orders to proper status values
UPDATE trades SET status = 'cancelled'
  WHERE status = 'closed' AND exit_reason = 'cancelled' AND limit_price IS NOT NULL;

UPDATE trades SET status = 'expired'
  WHERE status = 'closed' AND exit_reason = 'eod_pending' AND limit_price IS NOT NULL;

UPDATE trades SET status = 'invalidated'
  WHERE status = 'closed' AND exit_reason = 'invalidated' AND limit_price IS NOT NULL;

-- 3. Drop the column
ALTER TABLE trades DROP COLUMN exit_reason;
