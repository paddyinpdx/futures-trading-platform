-- Migration 075: Remove raw_score from trade_alert_qualifications
-- raw_score (confidence %) was informational only — gates now handle all qualification decisions

SET search_path TO public;

ALTER TABLE trade_alert_qualifications DROP COLUMN IF EXISTS raw_score;
DROP INDEX IF EXISTS idx_trade_alert_qualifications_raw_score;
