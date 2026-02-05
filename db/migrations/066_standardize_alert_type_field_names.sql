-- Migration 066: Standardize alert_types field names to lowercase acronyms
-- reversals → rev, fvg_reversal → fvgrev, prior_rth_low_high_scalp → hls

-- 1. Rename reversals → rev
UPDATE trading_profiles
SET settings = settings
  || jsonb_build_object(
       'qualification',
       (settings->'qualification')
       || jsonb_build_object(
            'alert_types',
            ((settings->'qualification'->'alert_types') - 'reversals')
            || jsonb_build_object('rev', settings->'qualification'->'alert_types'->'reversals')
          )
     )
WHERE settings->'qualification'->'alert_types' ? 'reversals';

-- 2. Rename fvg_reversal → fvgrev
UPDATE trading_profiles
SET settings = settings
  || jsonb_build_object(
       'qualification',
       (settings->'qualification')
       || jsonb_build_object(
            'alert_types',
            ((settings->'qualification'->'alert_types') - 'fvg_reversal')
            || jsonb_build_object('fvgrev', settings->'qualification'->'alert_types'->'fvg_reversal')
          )
     )
WHERE settings->'qualification'->'alert_types' ? 'fvg_reversal';

-- 3. Rename prior_rth_low_high_scalp → hls
UPDATE trading_profiles
SET settings = settings
  || jsonb_build_object(
       'qualification',
       (settings->'qualification')
       || jsonb_build_object(
            'alert_types',
            ((settings->'qualification'->'alert_types') - 'prior_rth_low_high_scalp')
            || jsonb_build_object('hls', settings->'qualification'->'alert_types'->'prior_rth_low_high_scalp')
          )
     )
WHERE settings->'qualification'->'alert_types' ? 'prior_rth_low_high_scalp';
