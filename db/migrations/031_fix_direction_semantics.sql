-- Migration: Fix direction field semantics
-- Direction should mean market direction (bullish/bearish), not buy/sell (long/short)
-- For options: derive from option_type (call=bullish, put=bearish)
-- For futures/stocks: keep existing bullish/bearish values

-- Step 1: Update existing "long" direction records to proper market direction
-- For options: use option_type to determine direction
UPDATE trades
SET direction = CASE
    WHEN option_type = 'call' THEN 'bullish'
    WHEN option_type = 'put' THEN 'bearish'
    ELSE 'bullish'  -- fallback for any edge cases
END
WHERE direction = 'long';

-- Step 2: Update any "short" direction records (if any exist)
UPDATE trades
SET direction = CASE
    WHEN option_type = 'call' THEN 'bearish'  -- short call = bearish
    WHEN option_type = 'put' THEN 'bullish'   -- short put = bullish
    ELSE 'bearish'  -- fallback
END
WHERE direction = 'short';

-- Step 3: Add constraint to enforce valid direction values
ALTER TABLE trades
ADD CONSTRAINT check_direction
CHECK (direction IN ('bullish', 'bearish'));

-- Add comment explaining the semantics
COMMENT ON COLUMN trades.direction IS 'Market direction: bullish (expecting price up) or bearish (expecting price down). For options: bullish=call, bearish=put.';
