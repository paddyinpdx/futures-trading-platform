-- Migration: Allow cancelled orders without option fields
-- Pending limit orders that are cancelled at market close never get filled,
-- so they don't have strike/option_price values

-- Drop the existing constraint
ALTER TABLE trades DROP CONSTRAINT check_option_fields_for_options;

-- Recreate with exception for pending status AND cancelled orders
ALTER TABLE trades ADD CONSTRAINT check_option_fields_for_options CHECK (
    -- Option fields required when instrument_type='option' AND not pending AND not cancelled
    (instrument_type = 'option' AND status != 'pending' AND exit_reason IS DISTINCT FROM 'cancelled' AND option_type IS NOT NULL AND strike IS NOT NULL AND entry_option_price IS NOT NULL)
    -- Non-option instruments don't need option fields
    OR instrument_type != 'option'
    -- Pending orders are allowed without option fields (filled when limit triggers)
    OR status = 'pending'
    -- Cancelled orders that were never filled don't have option fields
    OR exit_reason = 'cancelled'
);

COMMENT ON CONSTRAINT check_option_fields_for_options ON trades IS
    'Option fields (option_type, strike, entry_option_price) required for options except pending or cancelled orders';
