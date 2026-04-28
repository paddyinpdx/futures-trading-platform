-- Change trades.bracket_state default from 'closed' to 'pending'.
--
-- Migration 137 introduced bracket_state with default 'closed' so existing
-- rows would backfill cleanly. But fresh trade rows (inserted post-migration)
-- inherited the same 'closed' default — which broke submit_bracket's CAS
-- transition (expected_state='pending') and silently produced naked positions
-- whose entry filled but whose exits were never placed.
--
-- The lifecycle starts at 'pending'; 'closed' belongs only to terminated
-- trades. This corrects the default for future inserts. Existing rows are
-- untouched.
SET search_path TO public;

ALTER TABLE trades ALTER COLUMN bracket_state SET DEFAULT 'pending';
