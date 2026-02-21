-- Migration 090: Convert all varchar(N) columns to text
--
-- PostgreSQL text and varchar have identical performance.
-- varchar(N) only adds a length check that causes problems (e.g.,
-- trade_skip_reason varchar(100) was truncating qualification reasons)
-- with zero benefit. This migration removes all varchar length limits.
--
-- Note: varchar(N) -> text is a metadata-only change in PostgreSQL;
-- no table rewrite occurs. Existing CHECK constraints continue to work
-- because they already cast to ::text for comparison.

SET search_path TO public;

-- backtest_runs
ALTER TABLE backtest_runs
    ALTER COLUMN name TYPE text,
    ALTER COLUMN profile_name TYPE text,
    ALTER COLUMN ticker TYPE text,
    ALTER COLUMN status TYPE text;

-- conditions
ALTER TABLE conditions
    ALTER COLUMN ticker TYPE text,
    ALTER COLUMN momentum_state TYPE text,
    ALTER COLUMN price_structure TYPE text,
    ALTER COLUMN source TYPE text;

-- gaps
ALTER TABLE gaps
    ALTER COLUMN ticker TYPE text,
    ALTER COLUMN direction TYPE text;

-- level_alerts
ALTER TABLE level_alerts
    ALTER COLUMN ticker TYPE text,
    ALTER COLUMN source TYPE text,
    ALTER COLUMN level_name TYPE text,
    ALTER COLUMN proximity_type TYPE text,
    ALTER COLUMN icons TYPE text;

-- levels
ALTER TABLE levels
    ALTER COLUMN ticker TYPE text,
    ALTER COLUMN name TYPE text,
    ALTER COLUMN source TYPE text,
    ALTER COLUMN display_name TYPE text;

-- trade_alert_qualifications
ALTER TABLE trade_alert_qualifications
    ALTER COLUMN trade_skip_reason TYPE text;

-- trade_alerts
ALTER TABLE trade_alerts
    ALTER COLUMN ticker TYPE text,
    ALTER COLUMN source TYPE text,
    ALTER COLUMN direction TYPE text,
    ALTER COLUMN icons TYPE text,
    ALTER COLUMN internal_source TYPE text;

-- trade_exits
ALTER TABLE trade_exits
    ALTER COLUMN exit_reason TYPE text;

-- trades
ALTER TABLE trades
    ALTER COLUMN ticker TYPE text,
    ALTER COLUMN direction TYPE text,
    ALTER COLUMN status TYPE text,
    ALTER COLUMN entry_order_id TYPE text,
    ALTER COLUMN price_source TYPE text,
    ALTER COLUMN trading_account TYPE text,
    ALTER COLUMN stop_order_id TYPE text;

-- trading_profiles
ALTER TABLE trading_profiles
    ALTER COLUMN name TYPE text;

-- zones
ALTER TABLE zones
    ALTER COLUMN ticker TYPE text,
    ALTER COLUMN name TYPE text;
