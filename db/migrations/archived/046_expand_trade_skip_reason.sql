-- Migration: 046_expand_trade_skip_reason.sql
-- Description: Change trade_skip_reason from VARCHAR(100) to TEXT
-- Reason: Skip reasons can be longer than 100 characters, especially when
--         including error messages or detailed qualification reasons.

SET search_path TO public;

-- Change column type from VARCHAR(100) to TEXT
ALTER TABLE trade_alert_qualifications
    ALTER COLUMN trade_skip_reason TYPE TEXT;

-- Update comment to reflect the change
COMMENT ON COLUMN trade_alert_qualifications.trade_skip_reason IS 'If qualified but blocked from trading (e.g., max_trades_3_reached), stores the reason. Changed to TEXT to accommodate longer error messages.';
