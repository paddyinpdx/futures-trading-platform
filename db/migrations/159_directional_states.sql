-- Directional-state store for the native confluence engine's overlays.
-- RSIDIR (Adaptive RSI) and TRCDIR (Trend Regime Change) each emit their current
-- bull/bear/none read per bar; the engine reads the latest and decays a stale
-- value to neutral. Latest-only: one row per (ticker, source), upserted.
SET search_path TO public;

CREATE TABLE IF NOT EXISTS directional_states (
    ticker     text NOT NULL,
    source     text NOT NULL,
    direction  text NOT NULL,
    timeframe  text,
    created_at timestamp with time zone NOT NULL DEFAULT now(),
    PRIMARY KEY (ticker, source)
);
