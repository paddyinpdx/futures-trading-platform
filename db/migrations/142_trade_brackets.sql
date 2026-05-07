-- Migration 142: Per-bracket side-table for parallel native IBKR brackets
-- See plans/parallel-native-brackets.md for the full redesign rationale.
--
-- The OCA-multi-TP bracket design failed live on 2026-05-07 (trade ab364f6a):
-- when TP1 filled in a stop=2/TP1=1/TP2=1 OCA, IBKR cancelled the entire
-- group instead of reducing the stop, leaving the position naked.
--
-- The new model decomposes one Keryx trade with N TP slots into N
-- independent native IBKR brackets, each parent + SL + TP at the qty of
-- its TP slice. Each bracket lands on IBKR's most-tested 3-leg primitive;
-- siblings don't share OCA semantics, so a TP fill on one bracket cannot
-- cascade to another bracket's SL.
--
-- This migration is schema-only. No application code reads or writes
-- trade_brackets yet; that lands in the BracketController refactor.
-- No backfill: there are no open trades at migration time, and the
-- existing denormalized columns on trades (entry_order_id, stop_order_id,
-- tp_order_ids) are kept in place for one release while the new code path
-- is wired up.

SET search_path TO public;

CREATE TABLE trade_brackets (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    trade_id uuid NOT NULL REFERENCES trades(id) ON DELETE CASCADE,
    target_index int NOT NULL,
    quantity int NOT NULL CHECK (quantity > 0),
    entry_order_id text,
    stop_order_id text,
    tp_order_id text,
    parent_status text,
    stop_status text,
    tp_status text,
    bracket_state text NOT NULL DEFAULT 'pending'
        CHECK (bracket_state IN (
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
        )),
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    UNIQUE (trade_id, target_index)
);

COMMENT ON TABLE  trade_brackets                 IS 'One row per native IBKR bracket (parent+SL+TP). N rows per Keryx trade — one per TP slot.';
COMMENT ON COLUMN trade_brackets.target_index    IS 'Which TP slot this bracket serves (0 or 1 in the current 2-TP invariant).';
COMMENT ON COLUMN trade_brackets.quantity        IS 'Contracts on this bracket. parent_qty == sl_qty == tp_qty within a bracket.';
COMMENT ON COLUMN trade_brackets.entry_order_id  IS 'IBKR orderId for the parent (entry) order of this bracket.';
COMMENT ON COLUMN trade_brackets.stop_order_id   IS 'IBKR orderId for this bracket''s stop loss leg.';
COMMENT ON COLUMN trade_brackets.tp_order_id     IS 'IBKR orderId for this bracket''s take-profit leg.';
COMMENT ON COLUMN trade_brackets.bracket_state   IS 'Per-bracket lifecycle state. Trade-level state aggregates from these.';

CREATE INDEX idx_trade_brackets_trade_id ON trade_brackets(trade_id);

-- Watchdog query target: scan only non-terminal brackets when reconciling
-- against IBKR every tick.
CREATE INDEX idx_trade_brackets_active_state ON trade_brackets(bracket_state)
    WHERE bracket_state NOT IN ('closed', 'closed_emergency', 'cancelled');
