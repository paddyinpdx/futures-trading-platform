-- Migration 063: Rename level_reversal → prior_rth_low_high_scalp, level_reversal_strategy → hls_strategy
-- in trading profile JSONB settings. Aligns DB with renamed Pydantic schemas (LVLREV → HLS).

-- 1. Rename qualification.alert_types.level_reversal → prior_rth_low_high_scalp
UPDATE trading_profiles
SET settings = settings
  #- '{qualification,alert_types,level_reversal}'
  || jsonb_build_object(
       'qualification',
       (settings->'qualification')
       || jsonb_build_object(
            'alert_types',
            ((settings->'qualification'->'alert_types') - 'level_reversal')
            || jsonb_build_object('prior_rth_low_high_scalp', settings->'qualification'->'alert_types'->'level_reversal')
          )
     )
WHERE settings->'qualification'->'alert_types' ? 'level_reversal';

-- 2. Rename level_reversal_strategy → hls_strategy
UPDATE trading_profiles
SET settings = (settings - 'level_reversal_strategy')
  || jsonb_build_object('hls_strategy', settings->'level_reversal_strategy')
WHERE settings ? 'level_reversal_strategy';
