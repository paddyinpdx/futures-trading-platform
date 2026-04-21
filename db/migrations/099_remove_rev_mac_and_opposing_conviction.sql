-- Migration 099: Remove REV, REVM, MAC trade alerts and related gate/exit settings
--
-- REV/REVM/MAC trade alerts have been permanently removed. This migration strips
-- their config keys plus the REV-only opposing_conviction gate and the
-- FVGREV.rev_dc_exit_enabled toggle from stored profiles and backtest snapshots.
--
-- Must run BEFORE code deploy (Pydantic extra="forbid" rejects unknown keys on
-- AlertTypesSettings). Historical trade_alerts rows with sources REV/REVM/MAC
-- are left untouched.

SET search_path TO public;

-- Strip from trading_profiles.settings
UPDATE trading_profiles
SET settings = settings
    #- '{qualification,alert_types,rev}'
    #- '{qualification,alert_types,mac}'
    #- '{qualification,alert_types,fvgrev,rev_dc_exit_enabled}'
    #- '{qualification,gates,opposing_conviction}'
WHERE settings ? 'qualification';

-- Strip from backtest_runs.config_snapshot
UPDATE backtest_runs
SET config_snapshot = config_snapshot
    #- '{qualification,alert_types,rev}'
    #- '{qualification,alert_types,mac}'
    #- '{qualification,alert_types,fvgrev,rev_dc_exit_enabled}'
    #- '{qualification,gates,opposing_conviction}'
WHERE config_snapshot IS NOT NULL
  AND config_snapshot ? 'qualification';
