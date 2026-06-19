-- 157_ematag_prime_guard.sql
--
-- EMATAG backtest prime staleness guard.
--
-- EMATAG is a NATIVE detector (not a TradingView alert). The in-backtest
-- dynamic detector is unreliable (under-emits + inflated slope off the
-- downsampled replay), so backtest EMATAG must come from a PRIMED backfill
-- batch (scripts/analysis/prime_ematag.py) — never the live in-BT detector.
--
-- This migration adds:
--   1) A fingerprint on each primed batch (backfill_history) so a backtest can
--      tell whether the primed EMATAG set is stale for the run's settings. The
--      fingerprint covers the detector config + the rollover offset-map version
--      + the detector code version; config_detail stores the full payload so
--      the guard can attribute WHICH input changed.
--   2) A breadcrumb table the 409 guard writes on every blocked run, recording
--      the exact window so the /backfill-ematag skill can infer it without
--      guessing (the blocked run itself is never persisted).
--
-- Design: plans/ematag-backtest-prime-guard.md

SET search_path TO public;

-- 1) Fingerprint storage on the primed batch (only EMATAG batches populate these).
ALTER TABLE backfill_history
    ADD COLUMN config_fingerprint TEXT NULL,
    ADD COLUMN config_detail JSONB NULL;

-- 2) Breadcrumb: one row per blocked backtest run, so the skill knows the window.
CREATE TABLE ematag_prime_requests (
    id            SERIAL PRIMARY KEY,
    ticker        TEXT NOT NULL,
    window_start  DATE NOT NULL,
    window_end    DATE NOT NULL,
    profile_name  TEXT NULL,
    requested_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at   TIMESTAMPTZ NULL  -- set only when a prime covering this window completes
);

-- Open (unresolved) requests are what the skill reads; partial index keeps it small.
CREATE INDEX idx_ematag_prime_requests_open
    ON ematag_prime_requests (ticker, requested_at DESC)
    WHERE resolved_at IS NULL;
