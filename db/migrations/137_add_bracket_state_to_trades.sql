-- Add bracket_state to trades table for the BracketController state machine.
-- Distinct from trades.status (the trader-facing high-level status).
-- bracket_state tracks the granular lifecycle of broker-side bracket orders.
--
-- See plans/bracket-redesign.md for the state diagram.
SET search_path TO public;

ALTER TABLE trades ADD COLUMN bracket_state text DEFAULT 'closed' NOT NULL;

ALTER TABLE trades ADD CONSTRAINT trades_bracket_state_check CHECK (
    bracket_state IN (
        'pending',
        'awaiting_entry',
        'placing_exits',
        'open',
        'modifying',
        'degraded',
        'closing',
        'closed',
        'closed_emergency',
        'cancelled'
    )
);

-- Backfill bracket_state from existing status. Live trades become 'open' so
-- the new BracketController treats them as already-bracketed; closed/cancelled
-- trades stay terminal.
UPDATE trades SET bracket_state = CASE
    WHEN status = 'open'        THEN 'open'
    WHEN status = 'closing'     THEN 'closing'
    WHEN status = 'closed'      THEN 'closed'
    WHEN status = 'pending'     THEN 'awaiting_entry'
    WHEN status = 'cancelled'   THEN 'cancelled'
    WHEN status = 'expired'     THEN 'cancelled'
    WHEN status = 'invalidated' THEN 'cancelled'
    ELSE 'closed'
END;

CREATE INDEX idx_trades_bracket_state ON trades (bracket_state)
    WHERE bracket_state IN ('pending', 'awaiting_entry', 'placing_exits', 'modifying', 'degraded');

COMMENT ON COLUMN trades.bracket_state IS 'Granular bracket lifecycle: pending, awaiting_entry, placing_exits, open, modifying, degraded, closing, closed, closed_emergency, cancelled. See plans/bracket-redesign.md.';
