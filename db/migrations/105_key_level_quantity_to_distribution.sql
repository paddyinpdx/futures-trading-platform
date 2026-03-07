-- Migration 105: Replace key_level.quantity with distribution + max_targets
--
-- Phase 2 of unified take profit: the resolver now distributes contracts
-- using a percentage-based distribution list instead of a fixed quantity.
--
-- Before: {"key_level": {"enabled": true, "quantity": 3}}
-- After:  {"key_level": {"enabled": true, "max_targets": 1, "distribution": [100], "min_target_spacing": 15.0}}

SET search_path TO public;

-- Update all profiles that have key_level settings
UPDATE trading_profiles
SET settings = jsonb_set(
    jsonb_set(
        jsonb_set(
            settings #- '{management,exit_settings,take_profit,key_level,quantity}',
            '{management,exit_settings,take_profit,key_level,max_targets}',
            '1'::jsonb
        ),
        '{management,exit_settings,take_profit,key_level,distribution}',
        '[100]'::jsonb
    ),
    '{management,exit_settings,take_profit,key_level,min_target_spacing}',
    '15.0'::jsonb
)
WHERE settings #> '{management,exit_settings,take_profit,key_level}' IS NOT NULL;
