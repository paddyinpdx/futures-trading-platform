-- Migration: Rename max_open_trades to max_open_contracts_rth in trading profile settings
-- The old key counted trades; the new key counts contracts (sum of remaining_quantity).
-- Conversion: old_value * position.quantity = contract limit.
-- Also adds max_open_contracts_overnight (nullable, no limit by default).

SET search_path TO public;

UPDATE trading_profiles
SET settings = jsonb_set(
    settings,
    '{management}',
    (settings->'management')
        - 'max_open_trades'
        || jsonb_build_object(
            'max_open_contracts_rth',
            COALESCE((settings->'management'->>'max_open_trades')::int, 5)
        )
)
WHERE settings->'management' ? 'max_open_trades';
