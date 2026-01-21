-- Rename schwab_account to trading_account
-- The column stores account context (Brokerage, Roth IRA, Backtest, etc.)
-- not specifically Schwab accounts

-- Rename the column
ALTER TABLE trades RENAME COLUMN schwab_account TO trading_account;

-- Update the column comment
COMMENT ON COLUMN trades.trading_account IS '[Identity] Account context: Brokerage, Roth IRA, Backtest, etc.';

-- Recreate the index with updated column reference
DROP INDEX IF EXISTS idx_trades_account;
CREATE INDEX idx_trades_account ON trades(trading_account, status);
