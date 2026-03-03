-- Migration 098: Remove MAC, ORB, HLS, FVGMO alert type configuration
--
-- Strips removed alert type keys from trading_profiles.settings and
-- backtest_runs.config_snapshot JSONB columns.
-- Must run BEFORE code deploy (Pydantic extra="forbid" rejects unknown keys).
-- Historical trade_alerts rows with these sources are left untouched.

SET search_path TO public;

-- Strip from trading_profiles.settings
UPDATE trading_profiles
SET settings = settings
    #- '{qualification,alert_types,mac}'
    #- '{qualification,alert_types,orb}'
    #- '{qualification,alert_types,hls}'
    #- '{qualification,alert_types,fvgmo}'
    #- '{hls_strategy}'
    #- '{management,exit_settings,scale_out}'
WHERE settings ? 'qualification'
   OR settings ? 'hls_strategy';

-- Strip from backtest_runs.config_snapshot
UPDATE backtest_runs
SET config_snapshot = config_snapshot
    #- '{qualification,alert_types,mac}'
    #- '{qualification,alert_types,orb}'
    #- '{qualification,alert_types,hls}'
    #- '{qualification,alert_types,fvgmo}'
    #- '{hls_strategy}'
    #- '{management,exit_settings,scale_out}'
WHERE config_snapshot IS NOT NULL
  AND (config_snapshot ? 'qualification' OR config_snapshot ? 'hls_strategy');
