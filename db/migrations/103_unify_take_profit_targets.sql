-- Migration: Unify take profit targets
-- Flatten take_profit.key_level + take_profit.remainder + scale_out.targets
-- into a single exit_settings.targets[] list.
-- Also migrate trade_exits exit_reason values.

SET search_path TO public;

-- 1. Migrate exit_reason in trade_exits:
--    key_level_tp:X -> tp:X
--    scale_out_tp -> tp:custom
--    remainder_tp -> tp:remainder
UPDATE trade_exits
SET exit_reason = 'tp:' || substring(exit_reason FROM 'key_level_tp:(.*)')
WHERE exit_reason LIKE 'key_level_tp:%';

UPDATE trade_exits
SET exit_reason = 'tp:custom'
WHERE exit_reason = 'scale_out_tp';

UPDATE trade_exits
SET exit_reason = 'tp:remainder'
WHERE exit_reason = 'remainder_tp';

-- 2. Migrate open trades' exit_settings to unified targets[] format
-- This handles trades that have take_profit.key_level resolved targets
DO $$
DECLARE
    trade_row RECORD;
    es JSONB;
    targets JSONB := '[]'::jsonb;
    kl JSONB;
    remainder JSONB;
    scale_out JSONB;
    t JSONB;
    level_name TEXT;
BEGIN
    FOR trade_row IN
        SELECT id, exit_settings
        FROM trades
        WHERE status IN ('open', 'pending')
          AND exit_settings IS NOT NULL
          AND exit_settings != '{}'::jsonb
          AND NOT (exit_settings ? 'targets')  -- Skip already migrated
    LOOP
        es := trade_row.exit_settings;
        targets := '[]'::jsonb;

        -- Extract key_level resolved target
        kl := es -> 'take_profit' -> 'key_level';
        IF kl IS NOT NULL AND kl ? 'target_points' THEN
            level_name := COALESCE(kl ->> 'level_name', 'key_level');
            -- Strip FVG price suffix (e.g., fvg_bull_25000.50 -> fvg_bull)
            IF level_name LIKE 'fvg_%' THEN
                -- Check if the last segment is numeric
                BEGIN
                    PERFORM (regexp_replace(level_name, '^.*_', ''))::numeric;
                    level_name := regexp_replace(level_name, '_[^_]+$', '');
                EXCEPTION WHEN OTHERS THEN
                    -- Not numeric, keep as-is
                END;
            END IF;

            targets := targets || jsonb_build_array(jsonb_build_object(
                'points', (kl ->> 'target_points')::numeric,
                'quantity', COALESCE((kl ->> 'quantity')::int, 1),
                'level', level_name,
                'origin', 'auto',
                'status', 'pending',
                'level_price', COALESCE((kl ->> 'level_price')::numeric, (kl ->> 'target_price')::numeric)
            ));
        END IF;

        -- Extract scale_out manual targets
        scale_out := es -> 'scale_out';
        IF scale_out IS NOT NULL AND scale_out ? 'targets' THEN
            FOR t IN SELECT * FROM jsonb_array_elements(scale_out -> 'targets')
            LOOP
                targets := targets || jsonb_build_array(jsonb_build_object(
                    'points', (t ->> 'points')::numeric,
                    'quantity', COALESCE((t ->> 'quantity')::int, 1),
                    'level', 'custom',
                    'origin', 'manual',
                    'status', CASE WHEN COALESCE((t ->> 'filled')::int, 0) >= COALESCE((t ->> 'quantity')::int, 1) THEN 'filled' ELSE 'pending' END
                ));
            END LOOP;
        END IF;

        -- Extract remainder target
        remainder := es -> 'take_profit' -> 'remainder';
        IF remainder IS NOT NULL AND (remainder ->> 'enabled')::boolean IS TRUE THEN
            targets := targets || jsonb_build_array(jsonb_build_object(
                'points', COALESCE((remainder ->> 'points')::numeric, 40.0),
                'quantity', 0,
                'level', 'remainder',
                'origin', 'auto',
                'status', 'pending'
            ));
        END IF;

        -- Sort targets by points (rebuild array sorted)
        IF jsonb_array_length(targets) > 0 THEN
            targets := (
                SELECT jsonb_agg(elem ORDER BY (elem ->> 'points')::numeric ASC)
                FROM jsonb_array_elements(targets) AS elem
            );

            -- Set targets[] and remove old keys
            es := jsonb_set(es, '{targets}', targets);
            es := es #- '{scale_out}';
            -- Keep take_profit for profile reference but remove resolved key_level
            IF es -> 'take_profit' ? 'key_level' THEN
                es := es #- '{take_profit,key_level}';
            END IF;

            UPDATE trades SET exit_settings = es WHERE id = trade_row.id;
        END IF;
    END LOOP;
END $$;
