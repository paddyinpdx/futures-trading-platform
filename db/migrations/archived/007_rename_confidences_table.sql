-- Migration 007: Rename confidences table to trade_alert_confidences
-- The table is specifically for trade alert qualification results

-- Rename the table
ALTER TABLE confidences RENAME TO trade_alert_confidences;

-- Rename constraints
ALTER TABLE trade_alert_confidences RENAME CONSTRAINT confidences_pkey TO trade_alert_confidences_pkey;
ALTER TABLE trade_alert_confidences RENAME CONSTRAINT confidences_raw_score_check TO trade_alert_confidences_raw_score_check;
ALTER TABLE trade_alert_confidences RENAME CONSTRAINT confidences_qualified_score_check TO trade_alert_confidences_qualified_score_check;
ALTER TABLE trade_alert_confidences RENAME CONSTRAINT confidences_alert_id_fkey TO trade_alert_confidences_alert_id_fkey;

-- Rename indexes
ALTER INDEX idx_confidences_alert_id RENAME TO idx_trade_alert_confidences_alert_id;
ALTER INDEX idx_confidences_created_at RENAME TO idx_trade_alert_confidences_created_at;
ALTER INDEX idx_confidences_qualification_action RENAME TO idx_trade_alert_confidences_qualification_action;
ALTER INDEX idx_confidences_scores RENAME TO idx_trade_alert_confidences_scores;
ALTER INDEX idx_confidences_trace RENAME TO idx_trade_alert_confidences_trace;

-- Update table comment
COMMENT ON TABLE trade_alert_confidences IS 'Stores raw and qualified confidence scores for trade alerts with full signal qualification details';
