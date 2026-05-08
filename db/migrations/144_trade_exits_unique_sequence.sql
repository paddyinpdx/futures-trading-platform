-- Migration 144: Enforce unique (trade_id, exit_sequence) on trade_exits
--
-- Closes the get_next_exit_sequence race documented in
-- plans/parallel-native-brackets.md (Session 2026-05-08, post-mortem
-- follow-up #2). On 2026-05-08 trade 3645652c ended up with two
-- exit_sequence=1 rows because two concurrent partial-close inserts
-- both read MAX(exit_sequence)=0 and both wrote sequence=1.
--
-- Pre-flight check (run on prod first):
--     SELECT trade_id, exit_sequence, COUNT(*) AS n
--       FROM trade_exits
--      GROUP BY trade_id, exit_sequence
--     HAVING COUNT(*) > 1;
-- Must return zero rows. Trade 3645652c was cleaned up manually before
-- this migration shipped; both prod and local were verified clean on
-- 2026-05-08.
--
-- The DO block below repeats the check at apply time so the migration
-- fails loudly (instead of the ALTER TABLE producing a confusing
-- "could not create unique index" error) if the pre-flight was skipped.

SET search_path TO public;

DO $$
DECLARE
    dup_count integer;
BEGIN
    SELECT COUNT(*) INTO dup_count FROM (
        SELECT 1
          FROM trade_exits
         GROUP BY trade_id, exit_sequence
        HAVING COUNT(*) > 1
    ) AS dups;

    IF dup_count > 0 THEN
        RAISE EXCEPTION
            'trade_exits has % duplicate (trade_id, exit_sequence) groups; '
            'clean these up before applying migration 144', dup_count;
    END IF;
END $$;

ALTER TABLE trade_exits
    ADD CONSTRAINT trade_exits_trade_id_exit_sequence_key
    UNIQUE (trade_id, exit_sequence);
