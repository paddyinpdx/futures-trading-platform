-- Add chart timeframe to indicator_heartbeats so the dashboard can show
-- the operator which TF each indicator is configured on (handy when
-- diagnosing a chart that's running on the wrong period).
--
-- Nullable because existing rows pre-date the lib bump (v48 → v49 in
-- indicators/libs/utils.pine); they'll fill in on the next HEARTBEAT
-- UPSERT once the bumped consumers are re-published on TradingView.

SET search_path TO public;

ALTER TABLE indicator_heartbeats
    ADD COLUMN timeframe TEXT NULL;
