-- Drop trades.approval_required and the restrictions config blob.
--
-- Both supported a profile-level "auto-trade restrictions" feature
-- (price/time conditions that diverted qualified alerts into a manual
-- approval queue). The flow was unused in production; the column was
-- always false on real trades. Removing both reduces the pending-order
-- surface area ahead of placing pending LMTs at the broker.
SET search_path TO public;

ALTER TABLE trades DROP COLUMN IF EXISTS approval_required;

-- Strip the restrictions array from every stored profile's settings
-- JSONB. The column itself stays; only the legacy key is removed.
UPDATE trading_profiles
SET settings = settings #- '{management,restrictions}'
WHERE settings #> '{management,restrictions}' IS NOT NULL;

-- Same strip on stored backtest config snapshots so re-running a historical
-- backtest doesn't carry the dead key forward (matches the pattern in
-- migrations 098 / 099). The Pydantic load-time shim already strips it,
-- so this is cleanup, not correctness.
UPDATE backtest_runs
SET config_snapshot = config_snapshot #- '{management,restrictions}'
WHERE config_snapshot #> '{management,restrictions}' IS NOT NULL;
