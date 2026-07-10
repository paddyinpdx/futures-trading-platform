-- Drop indicator_heartbeats: superseded by alert_observations.
--
-- The heartbeat ping now lands in alert_observations (source='HEARTBEAT',
-- indicator='PB_*') like every other inbound alert, and the unified coverage
-- service (services/coverage.py + constants/coverage.py) reads liveness from
-- there. The dedicated table and its /check-indicators-health endpoint are gone.
--
-- NOTE: indicator_values is a DIFFERENT table (backtester BB %B / 1m-200-SMA
-- cache) and is intentionally left untouched.

SET search_path TO public;

DROP TABLE IF EXISTS indicator_heartbeats;
