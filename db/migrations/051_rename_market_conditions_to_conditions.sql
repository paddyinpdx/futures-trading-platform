-- Migration: 051_rename_market_conditions_to_conditions.sql
-- Description: Rename market_conditions table to conditions for consistency

SET search_path TO public;

-- Rename the table
ALTER TABLE market_conditions RENAME TO conditions;

-- Rename the index (if it exists with the old name)
ALTER INDEX IF EXISTS market_conditions_pkey RENAME TO conditions_pkey;
ALTER INDEX IF EXISTS market_conditions_ticker_created_at_idx RENAME TO conditions_ticker_created_at_idx;
