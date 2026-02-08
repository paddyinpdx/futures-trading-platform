-- Migration: Rename trailing stop parameters from percentage to points
-- The trailing stop used trigger_pct/trail_pct (percentage of entry price) which
-- is unreachable for futures. Rename to trigger_points/trail_points (absolute points).
SET search_path TO public;

-- Step 1: Add new keys with values copied from old keys
UPDATE trading_profiles
SET settings = jsonb_set(
    jsonb_set(
        settings,
        '{management,exit_settings,trailing,trigger_points}',
        COALESCE(settings #> '{management,exit_settings,trailing,trigger_pct}', '10'::jsonb)
    ),
    '{management,exit_settings,trailing,trail_points}',
    COALESCE(settings #> '{management,exit_settings,trailing,trail_pct}', '5'::jsonb)
)
WHERE settings #> '{management,exit_settings,trailing,trigger_pct}' IS NOT NULL;

-- Step 2: Remove old keys
UPDATE trading_profiles
SET settings = settings
    #- '{management,exit_settings,trailing,trigger_pct}'
    #- '{management,exit_settings,trailing,trail_pct}'
WHERE settings #> '{management,exit_settings,trailing,trigger_pct}' IS NOT NULL
   OR settings #> '{management,exit_settings,trailing,trail_pct}' IS NOT NULL;
