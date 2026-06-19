-- 158_add_bracket_entry_abandoned_at.sql
--
-- Partial bracket-entry rejection → phantom-quantity ("ghost" trade) fix.
--
-- When a multi-bracket trade has one bracket entry FILL and another bracket
-- entry REJECTED by IBKR (e.g. code 201 insufficient margin), Keryx kept the
-- rejected bracket's quantity on the trade — it booked initial_quantity from
-- brackets *placed* rather than entries *filled*. The result was a phantom
-- contract that never existed at the broker (incident: trade a2ecf700,
-- 2026-06-19).
--
-- This column is the idempotency marker for dropping a dead bracket's quantity
-- exactly once: the drop is gated on a compare-and-set NULL → now(), so the
-- rejection event and the sibling's fill (which race, either ordering) can
-- never double-decrement.
--
-- Design: plans/partial-bracket-entry-rejection.md

SET search_path TO public;

ALTER TABLE keryx_brackets ADD COLUMN entry_abandoned_at timestamptz;

COMMENT ON COLUMN keryx_brackets.entry_abandoned_at IS 'Set once when this bracket''s entry went terminal-unfilled (rejected/cancelled before any fill) and its quantity was dropped from the trade. CAS NULL→now() makes the drop idempotent across the racing rejection/fill events.';
