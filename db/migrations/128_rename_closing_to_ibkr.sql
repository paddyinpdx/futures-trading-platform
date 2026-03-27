-- Rename closing_exit_reason and closing_initiated_at to clarify they are
-- IBKR-specific fields (two-phase close stash), not general trade lifecycle.
SET search_path TO public;

ALTER TABLE trades RENAME COLUMN closing_exit_reason TO ibkr_pending_exit_reason;
ALTER TABLE trades RENAME COLUMN closing_initiated_at TO ibkr_closing_initiated_at;
