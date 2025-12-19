-- Migration: Add live trading fields to trades table
-- Run this if you have an existing database
-- This is safe to run multiple times (IF NOT EXISTS checks)

DO $$
BEGIN
    -- Add option_symbol if it doesn't exist
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_name='trades' AND column_name='option_symbol') THEN
        ALTER TABLE trades ADD COLUMN option_symbol VARCHAR(50);
        RAISE NOTICE 'Added option_symbol column';
    END IF;

    -- Add entry_order_id if it doesn't exist
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_name='trades' AND column_name='entry_order_id') THEN
        ALTER TABLE trades ADD COLUMN entry_order_id VARCHAR(50);
        RAISE NOTICE 'Added entry_order_id column';
    END IF;

    -- Add exit_order_id if it doesn't exist
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_name='trades' AND column_name='exit_order_id') THEN
        ALTER TABLE trades ADD COLUMN exit_order_id VARCHAR(50);
        RAISE NOTICE 'Added exit_order_id column';
    END IF;

    -- Add is_live if it doesn't exist
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_name='trades' AND column_name='is_live') THEN
        ALTER TABLE trades ADD COLUMN is_live BOOLEAN DEFAULT false;
        RAISE NOTICE 'Added is_live column';
    END IF;

    RAISE NOTICE '✅ Migration complete - live trading fields added';
END $$;
