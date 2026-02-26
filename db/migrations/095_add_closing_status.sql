-- Add 'closing' trade status for fill-confirmed close workflow
-- Trades enter 'closing' when exit order is placed at IBKR,
-- and transition to 'closed' only after fill confirmation.

SET search_path TO public;

-- Add 'closing' to trades status check constraint
ALTER TABLE trades DROP CONSTRAINT trades_status_check;
ALTER TABLE trades ADD CONSTRAINT trades_status_check
  CHECK (status = ANY(ARRAY['open', 'closing', 'closed', 'pending', 'cancelled', 'expired', 'invalidated']));

-- When did we enter closing state (for timeout watchdog)
ALTER TABLE trades ADD COLUMN closing_initiated_at TIMESTAMPTZ;

-- Exit reason stashed on entry to closing state (finalize_close needs it later)
ALTER TABLE trades ADD COLUMN closing_exit_reason TEXT;
