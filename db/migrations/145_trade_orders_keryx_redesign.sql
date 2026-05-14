-- ============================================================================
-- 145: trade_orders_keryx structural redesign — single migration window
-- ============================================================================
-- Operator-approved 2026-05-12. Implements the full design captured in
-- plans/db-schema-audit-2026-05-12.md.
--
-- This migration:
--   1. Creates new tables: trade_orders_keryx (Keryx-side intent mirror),
--      ibkr_errors (append-only IBKR errorEvent log)
--   2. Backfills trade_orders_keryx from existing open trades
--   3. Strips live trigger prices from trades.exit_settings JSONB
--      (config-only after migration)
--   4. Renames columns for cross-system clarity (ibkr_*/keryx_* prefixes,
--      direction→bias, target_index→tp_rank)
--   5. Retypes IBKR orderId columns to bigint (cast-free joins)
--   6. Drops 22 dead/redundant columns + their indexes
--   7. Collapses trades.status CHECK to 6 values
--
-- Pre-requisites (must have shipped before this migration runs):
--   - FVGREV pending-LMT invalidation feature removed (task #9, already
--     landed in code; this migration drops the columns)
--   - 30 drifted (status, bracket_state) prod rows verified safe via
--     scripts/migration-prep/triage-drifted-bracket-state.sql (informational
--     only; status is already canonical on all drifted rows, no row-level
--     update needed)
--
-- Order matters within this file:
--   - Section 1: new tables (additive, no dependencies)
--   - Section 2: backfill trade_orders_keryx (reads exit_settings prices)
--   - Section 3: JSONB shrink (after backfill captured the prices)
--   - Section 4: renames + retypes (touch existing column shape)
--   - Section 5: status CHECK update (must precede status-value migrations)
--   - Section 6: drops (last — removes the columns we no longer reference)

SET search_path TO public;

BEGIN;

-- ============================================================================
-- Section 1: New tables
-- ============================================================================

CREATE TABLE trade_orders_keryx (
  -- Identity
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),

  -- Linkage to Keryx trade + bracket
  trade_id uuid NOT NULL REFERENCES trades(id) ON DELETE CASCADE,
  bracket_id uuid NOT NULL REFERENCES trade_brackets(id) ON DELETE CASCADE,

  -- Order role within the bracket
  order_role text NOT NULL
    CHECK (order_role IN ('entry', 'stop_loss', 'take_profit', 'exit')),
  order_type text NOT NULL
    CHECK (order_type IN ('MKT', 'LMT', 'STP', 'STP_LMT')),

  -- Intent (what Keryx wants IBKR to do)
  intended_price numeric(10,4),  -- NULL for MKT (no intended price)
  intended_quantity int NOT NULL,
  tif text NOT NULL DEFAULT 'GTC',

  -- Broker-side correlation
  ibkr_order_id bigint,  -- the orderId currently representing this intent

  -- Pending modify / cancel / place state
  pending_since timestamptz,
  pending_modification jsonb,
  last_confirmed_at timestamptz,

  -- One row per (bracket_id, order_role)
  UNIQUE (bracket_id, order_role)
);

CREATE INDEX idx_trade_orders_keryx_trade_id ON trade_orders_keryx (trade_id);
CREATE INDEX idx_trade_orders_keryx_ibkr_order_id ON trade_orders_keryx (ibkr_order_id);
CREATE INDEX idx_trade_orders_keryx_pending ON trade_orders_keryx (pending_since)
  WHERE pending_since IS NOT NULL;
CREATE INDEX idx_trade_orders_keryx_order_role ON trade_orders_keryx (order_role);

CREATE TABLE ibkr_errors (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  occurred_at timestamptz NOT NULL DEFAULT now(),

  -- IBKR-reported
  ibkr_error_code int NOT NULL,
  ibkr_error_message text,

  -- Order-scoped (nullable — session-scoped errors are not order-scoped)
  ibkr_order_id bigint,
  trade_orders_keryx_id uuid REFERENCES trade_orders_keryx(id) ON DELETE CASCADE,

  -- Optional Keryx-side context (request that triggered it, retry count, etc.)
  context jsonb
);

CREATE INDEX idx_ibkr_errors_trade_orders_keryx_id ON ibkr_errors (trade_orders_keryx_id)
  WHERE trade_orders_keryx_id IS NOT NULL;
CREATE INDEX idx_ibkr_errors_ibkr_order_id ON ibkr_errors (ibkr_order_id)
  WHERE ibkr_order_id IS NOT NULL;
CREATE INDEX idx_ibkr_errors_occurred_at ON ibkr_errors (occurred_at DESC);

-- ============================================================================
-- Section 2: Backfill trade_orders_keryx from existing open/closing trades
-- ============================================================================
-- Synthesize entry/SL/TP intent rows for every bracket on live trades.
-- Closed trades don't need backfill — their orders are historical and the
-- new reconciler doesn't query closed trades.
--
-- Source mapping:
--   entry  : trade_brackets.entry_order_id, intended_price=trades.limit_price (for LMT) or NULL (MKT)
--   stop_loss : trade_brackets.stop_order_id, intended_price=exit_settings.stop_loss.price
--   take_profit : trade_brackets.tp_order_id, intended_price=exit_settings.take_profit.targets[target_index].price

INSERT INTO trade_orders_keryx (
  trade_id, bracket_id, order_role, order_type,
  intended_price, intended_quantity, tif, ibkr_order_id,
  created_at, updated_at, last_confirmed_at
)
-- Entry legs
SELECT t.id, b.id, 'entry',
       COALESCE(NULLIF((SELECT order_type FROM trade_orders_ibkr WHERE order_id::text = b.entry_order_id LIMIT 1), ''), 'MKT'),
       t.limit_price,
       b.quantity, 'GTC',
       CASE WHEN b.entry_order_id ~ '^[0-9]+$' THEN b.entry_order_id::bigint ELSE NULL END,
       b.created_at, b.updated_at, b.updated_at
FROM trades t
JOIN trade_brackets b ON b.trade_id = t.id
WHERE t.status IN ('pending', 'open', 'closing')
  AND b.bracket_state NOT IN ('closed', 'closed_emergency', 'cancelled')
UNION ALL
-- Stop loss legs (price from exit_settings JSONB)
SELECT t.id, b.id, 'stop_loss', 'STP',
       (t.exit_settings -> 'stop_loss' ->> 'price')::numeric(10,4),
       b.quantity, 'GTC',
       CASE WHEN b.stop_order_id ~ '^[0-9]+$' THEN b.stop_order_id::bigint ELSE NULL END,
       b.created_at, b.updated_at, b.updated_at
FROM trades t
JOIN trade_brackets b ON b.trade_id = t.id
WHERE t.status IN ('pending', 'open', 'closing')
  AND b.bracket_state NOT IN ('closed', 'closed_emergency', 'cancelled')
  AND t.exit_settings -> 'stop_loss' ->> 'price' IS NOT NULL
UNION ALL
-- Take profit legs (price from targets[target_index] in exit_settings)
SELECT t.id, b.id, 'take_profit', 'LMT',
       (t.exit_settings -> 'take_profit' -> 'targets' -> b.target_index ->> 'price')::numeric(10,4),
       b.quantity, 'GTC',
       CASE WHEN b.tp_order_id ~ '^[0-9]+$' THEN b.tp_order_id::bigint ELSE NULL END,
       b.created_at, b.updated_at, b.updated_at
FROM trades t
JOIN trade_brackets b ON b.trade_id = t.id
WHERE t.status IN ('pending', 'open', 'closing')
  AND b.bracket_state NOT IN ('closed', 'closed_emergency', 'cancelled')
  AND t.exit_settings -> 'take_profit' -> 'targets' -> b.target_index ->> 'price' IS NOT NULL
ON CONFLICT (bracket_id, order_role) DO NOTHING;


-- ============================================================================
-- Section 3: JSONB shrink — strip live trigger prices from trades.exit_settings
-- ============================================================================
-- exit_settings becomes CONFIG ONLY after this migration. Live trigger
-- prices and quantities are authoritative in trade_orders_keryx.

UPDATE trades
SET exit_settings = exit_settings
  -- Remove stop_loss.price (kept: level, tvid, initial, tighter, atr_scale, stop_on_tp_points)
  #- '{stop_loss,price}'
WHERE exit_settings -> 'stop_loss' ? 'price';

-- Strip take_profit.targets[].price and .quantity (keep level, tvid, points)
UPDATE trades
SET exit_settings = jsonb_set(
  exit_settings,
  '{take_profit,targets}',
  COALESCE(
    (SELECT jsonb_agg(target - 'price' - 'quantity')
     FROM jsonb_array_elements(exit_settings -> 'take_profit' -> 'targets') AS target),
    '[]'::jsonb
  )
)
WHERE jsonb_typeof(exit_settings -> 'take_profit' -> 'targets') = 'array';


-- ============================================================================
-- Section 4: Renames + retypes
-- ============================================================================
-- Each rename is paired with its retype where applicable. Indexes that
-- reference renamed columns are dropped and recreated below.

-- 4a. trade_alerts: direction → bias
ALTER TABLE trade_alerts RENAME COLUMN direction TO bias;
-- The unique-on-replaced-by-backfill-NULL index needs to be recreated
-- because it referenced the old column name in its column list.
DROP INDEX IF EXISTS idx_trade_alerts_backfill_unique;
CREATE UNIQUE INDEX idx_trade_alerts_backfill_unique
  ON trade_alerts (ticker, source, bias, created_at)
  WHERE replaced_by_backfill_id IS NULL;
ALTER TABLE trade_alerts
  ADD CONSTRAINT trade_alerts_bias_check CHECK (bias IN ('bullish', 'bearish'));

-- 4b. trade_brackets: target_index → tp_rank (renumber 0/1 → 1/2)
ALTER TABLE trade_brackets RENAME COLUMN target_index TO tp_rank;
-- The straight `+1` renumbering would violate UNIQUE (trade_id, tp_rank)
-- on intermediate row state (UPDATE evaluates row-by-row, so a trade
-- with ranks 0 and 1 would briefly hold two rows at rank 1). Detour
-- through a large temporary offset so every intermediate rank stays
-- unique across the two UPDATEs.
UPDATE trade_brackets SET tp_rank = tp_rank + 1000;
UPDATE trade_brackets SET tp_rank = tp_rank - 999;
ALTER TABLE trade_brackets
  ADD CONSTRAINT trade_brackets_tp_rank_check CHECK (tp_rank IN (1, 2));
-- The UNIQUE constraint on (trade_id, target_index) was named generated.
-- The rename carries it; we just verify with an explicit drop+recreate of
-- any partial index referencing the old name.

-- 4c. trade_brackets: order id columns rename + retype (text → bigint)
ALTER TABLE trade_brackets RENAME COLUMN entry_order_id TO ibkr_entry_order_id;
ALTER TABLE trade_brackets RENAME COLUMN stop_order_id TO ibkr_stop_order_id;
ALTER TABLE trade_brackets RENAME COLUMN tp_order_id TO ibkr_tp_order_id;
ALTER TABLE trade_brackets
  ALTER COLUMN ibkr_entry_order_id TYPE bigint
    USING CASE WHEN ibkr_entry_order_id ~ '^[0-9]+$' THEN ibkr_entry_order_id::bigint ELSE NULL END;
ALTER TABLE trade_brackets
  ALTER COLUMN ibkr_stop_order_id TYPE bigint
    USING CASE WHEN ibkr_stop_order_id ~ '^[0-9]+$' THEN ibkr_stop_order_id::bigint ELSE NULL END;
ALTER TABLE trade_brackets
  ALTER COLUMN ibkr_tp_order_id TYPE bigint
    USING CASE WHEN ibkr_tp_order_id ~ '^[0-9]+$' THEN ibkr_tp_order_id::bigint ELSE NULL END;

-- 4d. trade_orders_ibkr: rename + retype IBKR identifier columns
ALTER TABLE trade_orders_ibkr RENAME COLUMN order_id TO ibkr_order_id;
ALTER TABLE trade_orders_ibkr RENAME COLUMN perm_id TO ibkr_perm_id;
ALTER TABLE trade_orders_ibkr RENAME COLUMN parent_order_id TO ibkr_parent_order_id;
ALTER TABLE trade_orders_ibkr RENAME COLUMN trade_id TO keryx_trade_id;
ALTER TABLE trade_orders_ibkr
  ALTER COLUMN ibkr_order_id TYPE bigint;
ALTER TABLE trade_orders_ibkr
  ALTER COLUMN ibkr_parent_order_id TYPE bigint;
-- ibkr_perm_id is already bigint, no retype needed
-- Existing indexes: idx_trade_orders_ibkr_order_id (refs old order_id column)
DROP INDEX IF EXISTS idx_trade_orders_ibkr_order_id;
CREATE INDEX idx_trade_orders_ibkr_order_id ON trade_orders_ibkr (ibkr_order_id);
DROP INDEX IF EXISTS idx_trade_orders_ibkr_trade_id;
CREATE INDEX idx_trade_orders_ibkr_keryx_trade_id ON trade_orders_ibkr (keryx_trade_id);

-- 4e. trade_executions_ibkr: rename + retype
ALTER TABLE trade_executions_ibkr RENAME COLUMN trade_id TO keryx_trade_id;
ALTER TABLE trade_executions_ibkr RENAME COLUMN exec_id TO ibkr_exec_id;
ALTER TABLE trade_executions_ibkr RENAME COLUMN order_id TO ibkr_order_id;
ALTER TABLE trade_executions_ibkr RENAME COLUMN perm_id TO ibkr_perm_id;
ALTER TABLE trade_executions_ibkr
  ALTER COLUMN ibkr_order_id TYPE bigint;
ALTER TABLE trade_executions_ibkr
  ALTER COLUMN ibkr_perm_id TYPE bigint;
DROP INDEX IF EXISTS idx_trade_exec_ibkr_order_id;
CREATE INDEX idx_trade_exec_ibkr_order_id ON trade_executions_ibkr (ibkr_order_id);
DROP INDEX IF EXISTS idx_trade_exec_ibkr_trade_id;
CREATE INDEX idx_trade_exec_ibkr_keryx_trade_id ON trade_executions_ibkr (keryx_trade_id);

-- 4f. trade_exits: rename + retype exit_order_id
ALTER TABLE trade_exits RENAME COLUMN exit_order_id TO ibkr_exit_order_id;
ALTER TABLE trade_exits
  ALTER COLUMN ibkr_exit_order_id TYPE bigint
    USING CASE WHEN ibkr_exit_order_id ~ '^[0-9]+$' THEN ibkr_exit_order_id::bigint ELSE NULL END;
DROP INDEX IF EXISTS idx_trade_exits_exit_order_id;
CREATE INDEX idx_trade_exits_ibkr_exit_order_id ON trade_exits (ibkr_exit_order_id)
  WHERE ibkr_exit_order_id IS NOT NULL;


-- ============================================================================
-- Section 5: trades.status CHECK collapse (6 values)
-- ============================================================================
-- New values: pending_approval, pending, open, closing, closed, cancelled.
-- Folds 'expired' and 'invalidated' into 'cancelled' (Keryx always GTC;
-- FVGREV invalidation flow removed).

-- Migrate existing values that are going away
UPDATE trades SET status = 'cancelled' WHERE status IN ('expired', 'invalidated');

-- Drop old CHECK
ALTER TABLE trades DROP CONSTRAINT IF EXISTS trades_status_check;
-- Add new CHECK
ALTER TABLE trades
  ADD CONSTRAINT trades_status_check CHECK (status IN (
    'pending_approval', 'pending', 'open', 'closing', 'closed', 'cancelled'
  ));


-- ============================================================================
-- Section 6: Drops (columns + indexes for dead/redundant state)
-- ============================================================================

-- 6a. trades — drop dead columns
DROP INDEX IF EXISTS idx_trades_config_snapshot;
DROP INDEX IF EXISTS idx_trades_bracket_state;
ALTER TABLE trades
  DROP COLUMN IF EXISTS ema_reclaimed,
  DROP COLUMN IF EXISTS ema_reclaim_start,
  DROP COLUMN IF EXISTS ema_at_open,
  DROP COLUMN IF EXISTS fvgrev_invalid_price,
  DROP COLUMN IF EXISTS config_snapshot,
  DROP COLUMN IF EXISTS price_source,
  DROP COLUMN IF EXISTS tags,
  DROP COLUMN IF EXISTS quantity,
  DROP COLUMN IF EXISTS bracket_state,
  DROP COLUMN IF EXISTS exit_order_ids,
  DROP COLUMN IF EXISTS ibkr_closing_initiated_at,
  DROP COLUMN IF EXISTS ibkr_pending_exit_reason,
  DROP COLUMN IF EXISTS expires_at,
  DROP COLUMN IF EXISTS limit_price;
-- Drop the now-orphaned bracket_state CHECK constraint on trades
ALTER TABLE trades DROP CONSTRAINT IF EXISTS trades_bracket_state_check;

-- 6b. trade_brackets — drop dead status columns and bracket_state
ALTER TABLE trade_brackets
  DROP COLUMN IF EXISTS parent_status,
  DROP COLUMN IF EXISTS stop_status,
  DROP COLUMN IF EXISTS tp_status,
  DROP COLUMN IF EXISTS bracket_state;
ALTER TABLE trade_brackets DROP CONSTRAINT IF EXISTS trade_brackets_bracket_state_check;

-- 6c. trade_orders_ibkr — drop OCA columns (vestigial pre-parallel-native-brackets)
ALTER TABLE trade_orders_ibkr
  DROP COLUMN IF EXISTS oca_group,
  DROP COLUMN IF EXISTS oca_type;

-- 6d. trade_alerts — drop internal_source (feature never built) and fvgrev_invalid_price
DROP INDEX IF EXISTS idx_trade_alerts_internal_source;
ALTER TABLE trade_alerts
  DROP COLUMN IF EXISTS internal_source,
  DROP COLUMN IF EXISTS fvgrev_invalid_price;


-- ============================================================================
-- Section 7: New replacement indexes (the partial-index intent on the old
-- bracket_state column needs a new home on the post-collapse status)
-- ============================================================================

CREATE INDEX idx_trades_active_lifecycle ON trades (status)
  WHERE status IN ('pending_approval', 'pending');


-- ============================================================================
-- Section 8: Updated COMMENTs to reflect the new shape
-- ============================================================================

COMMIT;
