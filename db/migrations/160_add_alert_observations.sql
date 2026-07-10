-- TV Alert Coverage Phase 0 (M0) — one observed-side table for every inbound TV alert.
--
-- Coverage asks "what should be arriving, on which ticker, at what chart TF, attested how".
-- Today the observed side is scattered: heartbeat-attested sources live in
-- indicator_heartbeats, data-attested ones are inferred by fanning MIN/MAX(created_at)
-- queries across levels/zones/directional_states. Neither records the CHART timeframe for a
-- level source (`levels` has no timeframe column at all), so an indicator moved 5m->15m is
-- invisible.
--
-- alert_observations is written on EVERY inbound TV alert — level, trade, or heartbeat —
-- keyed by the alert's ACTUAL timeframe, never the expected one. Recording a wrong-TF alert
-- is the point: dropping it destroys the evidence of the misconfiguration.
--
-- TODO(M6, not before the 2026-07-10 06:35 PT resurrection test): drop indicator_heartbeats.
-- It is deliberately NOT dropped here — its consumers (handlers/alerts.py, routers/alerts.py,
-- the liveness tests) still read it until M4, and deleting the PB_POWER_MOVE / PB_SMC /
-- PB_VMVT rows' successors would destroy the evidence that test depends on.
--
-- Plan: plans/tv-alert-coverage-phase0.md

SET search_path TO public;

CREATE TABLE IF NOT EXISTS alert_observations (
    source       text NOT NULL,                 -- RVW | KDL | FVG | HEARTBEAT | ...
    ticker       text NOT NULL,
    tf           text NOT NULL DEFAULT 'unknown',
    -- PB_* name, meaningful only when source = 'HEARTBEAT'. NOT NULL (with '' for every
    -- other source) because it is part of the key: the plan's PRIMARY KEY (source, ticker,
    -- tf) collapses all 8 MNQ heartbeat indicators at tf='5' into a single row, and all 17
    -- prod heartbeat rows into 5. The indicator IS the identity of a heartbeat observation.
    indicator    text NOT NULL DEFAULT '',
    last_seen_at timestamptz NOT NULL,
    PRIMARY KEY (source, ticker, tf, indicator)
);

-- Fold the existing heartbeats in. timeframe is nullable there (the five level indicators
-- that no longer call emit_heartbeat left it NULL); those become tf='unknown', which is
-- data, not a legacy code path.
--
-- ON CONFLICT cannot fire on a fresh apply — indicator_heartbeats' PK is
-- (indicator_name, ticker), which maps 1:1 onto the target key. It is here so this
-- migration is re-runnable, matching the CREATE TABLE IF NOT EXISTS above.
INSERT INTO alert_observations (source, ticker, tf, indicator, last_seen_at)
SELECT 'HEARTBEAT', ticker, coalesce(timeframe, 'unknown'), indicator_name, last_seen_at
FROM indicator_heartbeats
ON CONFLICT (source, ticker, tf, indicator) DO UPDATE
    SET last_seen_at = GREATEST(alert_observations.last_seen_at, EXCLUDED.last_seen_at);
