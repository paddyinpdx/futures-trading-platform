-- ============================================================================
-- Drop tv_converged_at from contract_rollovers
-- ============================================================================
-- The convergence-detection mechanism (check_convergence / mark_tv_converged)
-- was never wired into any live code path, so this column was NULL for every
-- rollover and the ContractRolloverBanner "TV converged" branch was permanently
-- unreachable. Convergence is judged manually by the operator (compare recent
-- TV trade_alerts.price vs IBKR prices.price) before CSV backfill + dismiss.
-- Removing the dead column and its dead writers.
-- ============================================================================

SET search_path TO public;

BEGIN;

ALTER TABLE contract_rollovers DROP COLUMN IF EXISTS tv_converged_at;

COMMIT;
