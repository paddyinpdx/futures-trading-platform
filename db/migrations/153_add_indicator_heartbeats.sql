-- Indicator heartbeats — one row per (indicator_name, ticker).
-- UPSERTed on each HEARTBEAT webhook so /alerts/check-indicators-health
-- can detect when a TradingView alert has expired (TV silently pauses
-- alerts that hit quota or get disabled).
--
-- Heartbeats fire from each indicator twice daily (06:00 + 16:00 PT)
-- so an outage shows up within a single session.

SET search_path TO public;

CREATE TABLE indicator_heartbeats (
    indicator_name TEXT NOT NULL,
    ticker         TEXT NOT NULL,
    last_seen_at   TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (indicator_name, ticker)
);

CREATE INDEX idx_indicator_heartbeats_last_seen
    ON indicator_heartbeats (last_seen_at DESC);
