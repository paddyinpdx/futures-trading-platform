-- Migration 064: Merge death_cross + golden_cross → mac in profile alert_types
-- These were always the same MAC source with one UI toggle. Simplify to single field.

-- Merge: if either death_cross or golden_cross was enabled, mac is enabled.
-- Use death_cross ticker (they were always set together by the UI).
UPDATE trading_profiles
SET settings = jsonb_set(
    settings,
    '{qualification,alert_types}',
    (
        ((settings->'qualification'->'alert_types') - 'death_cross' - 'golden_cross')
        || jsonb_build_object(
            'mac',
            CASE
                WHEN (settings->'qualification'->'alert_types'->'death_cross'->>'enabled')::boolean
                  OR (settings->'qualification'->'alert_types'->'golden_cross'->>'enabled')::boolean
                THEN jsonb_build_object(
                    'enabled', true,
                    'trade_alert_ticker',
                    COALESCE(
                        settings->'qualification'->'alert_types'->'death_cross'->'trade_alert_ticker',
                        settings->'qualification'->'alert_types'->'golden_cross'->'trade_alert_ticker'
                    )
                )
                ELSE jsonb_build_object('enabled', false, 'trade_alert_ticker', null)
            END
        )
    )
)
WHERE settings->'qualification'->'alert_types' ? 'death_cross'
   OR settings->'qualification'->'alert_types' ? 'golden_cross';
