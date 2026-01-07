-- Migration: Add instrument_type for direct ticker trading (futures, stocks)
-- This enables trading futures (MES1, MNQ1) directly without options

-- 1. Add instrument_type discriminator column
ALTER TABLE trades ADD COLUMN instrument_type VARCHAR(20) DEFAULT 'option' NOT NULL;

-- 2. Add constraint for valid instrument types
ALTER TABLE trades ADD CONSTRAINT check_instrument_type
    CHECK (instrument_type IN ('option', 'stock', 'future'));

-- 3. Make option-specific fields nullable (they were NOT NULL)
ALTER TABLE trades ALTER COLUMN option_type DROP NOT NULL;
ALTER TABLE trades ALTER COLUMN strike DROP NOT NULL;
ALTER TABLE trades ALTER COLUMN entry_option_price DROP NOT NULL;

-- 4. Add constraint: option fields required only when instrument_type='option'
ALTER TABLE trades ADD CONSTRAINT check_option_fields_for_options CHECK (
    (instrument_type = 'option' AND option_type IS NOT NULL AND strike IS NOT NULL AND entry_option_price IS NOT NULL)
    OR instrument_type != 'option'
);

-- 5. Add contract_multiplier for futures P&L calculation
-- Options: 100 (standard), MES: 5, MNQ: 2
ALTER TABLE trades ADD COLUMN contract_multiplier INTEGER DEFAULT 100;

-- 6. Add index for filtering by instrument type
CREATE INDEX idx_trades_instrument_type ON trades(instrument_type, status);

-- 7. Update target_mode constraint to include 'price_pct' for direct instruments
ALTER TABLE trades DROP CONSTRAINT check_target_mode;
ALTER TABLE trades ADD CONSTRAINT check_target_mode
    CHECK (target_mode IN ('option_pct', 'spx_price', 'price_pct'));

-- 8. Add comments
COMMENT ON COLUMN trades.instrument_type IS '[Setup] Instrument type: option, stock, or future';
COMMENT ON COLUMN trades.contract_multiplier IS '[Setup] Contract multiplier for P&L (options=100, MES=5, MNQ=2)';
