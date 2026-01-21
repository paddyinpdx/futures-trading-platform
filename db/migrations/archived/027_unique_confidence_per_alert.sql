-- Migration: Add unique constraint on alert_id in trade_alert_confidences
-- Fixes bug where batch reprocessing created duplicate confidence records
-- NOTE: The duplicates are from backtest trades which can be regenerated

-- Step 1: Delete backtest trades that reference duplicate confidences
-- (keep the trade referencing the FIRST confidence for each alert, delete others)
DELETE FROM trades
WHERE id IN (
    SELECT t.id
    FROM trades t
    JOIN trade_alert_confidences c ON t.trade_alert_confidence_id = c.id
    WHERE c.alert_id IN (
        SELECT alert_id FROM trade_alert_confidences GROUP BY alert_id HAVING COUNT(*) > 1
    )
    AND t.backtest_run_id IS NOT NULL  -- Only delete backtest trades
    AND c.id NOT IN (
        SELECT DISTINCT ON (alert_id) id
        FROM trade_alert_confidences
        ORDER BY alert_id, created_at ASC
    )
);

-- Step 2: Delete duplicate confidences, keeping the oldest one per alert
DELETE FROM trade_alert_confidences
WHERE id NOT IN (
    SELECT DISTINCT ON (alert_id) id
    FROM trade_alert_confidences
    ORDER BY alert_id, created_at ASC
);

-- Step 3: Add unique constraint on alert_id
CREATE UNIQUE INDEX trade_alert_confidences_alert_id_unique ON trade_alert_confidences (alert_id);
