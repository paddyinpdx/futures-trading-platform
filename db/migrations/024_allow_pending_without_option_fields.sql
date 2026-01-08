-- Migration: Allow pending trades without option fields
-- Pending limit orders don't have strike/option_price until the limit is triggered

-- Drop the existing constraint
ALTER TABLE trades DROP CONSTRAINT check_option_fields_for_options;

-- Recreate with exception for pending status
ALTER TABLE trades ADD CONSTRAINT check_option_fields_for_options CHECK (
    -- Option fields required when instrument_type='option' AND not pending
    (instrument_type = 'option' AND status != 'pending' AND option_type IS NOT NULL AND strike IS NOT NULL AND entry_option_price IS NOT NULL)
    -- Non-option instruments don't need option fields
    OR instrument_type != 'option'
    -- Pending orders are allowed without option fields (filled when limit triggers)
    OR status = 'pending'
);

COMMENT ON CONSTRAINT check_option_fields_for_options ON trades IS
    'Option fields (option_type, strike, entry_option_price) required for options except pending orders';
