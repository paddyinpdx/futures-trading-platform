-- Migration 012: Migrate informational alerts to level_alerts
-- Moves Golden/Death Cross and level proximity alerts from old alerts table to level_alerts

INSERT INTO level_alerts (
    id,
    created_at,
    ticker,
    source,
    level_name,
    level_price,
    current_price,
    distance,
    proximity_type,
    message,
    icons
)
SELECT
    a.id,
    a.timestamp,
    a.ticker,

    -- Determine source from message
    CASE
        WHEN a.source IS NOT NULL AND a.source != '' THEN a.source

        -- Moving Averages (MA)
        WHEN a.message ILIKE '%golden cross%' OR a.message ILIKE '%death cross%' THEN 'MA'
        WHEN a.message ILIKE '%1m%sma%' OR a.message ILIKE '%5m%ema%' THEN 'MA'
        WHEN a.message ILIKE '%daily%ema%' OR a.message ILIKE '%d ema%' OR a.message ILIKE '%d sma%' THEN 'MA'

        -- Key Daily Levels (KDL)
        WHEN a.message ILIKE '%settlement%' OR a.message ILIKE '%halfback%' OR
             a.message ILIKE '%prior rth%' OR a.message ILIKE '%on high%' OR a.message ILIKE '%on low%' THEN 'KDL'

        -- Market Profile / VWAP Levels (MPL)
        WHEN a.message ILIKE '%vwap%' OR a.message ILIKE '%poc%' OR a.message ILIKE '%vah%' OR a.message ILIKE '%val%' THEN 'MPL'

        ELSE 'unknown'
    END as source,

    -- Extract level name from message
    -- Order matters: check more specific patterns first
    CASE
        -- Moving average crossovers
        WHEN a.message ILIKE '%golden cross%' THEN 'golden_cross'
        WHEN a.message ILIKE '%death cross%' THEN 'death_cross'

        -- Key daily levels
        WHEN a.message ILIKE '%settlement%' THEN 'settlement'
        WHEN a.message ILIKE '%prior rth high%' OR a.message ILIKE '%prev rth high%' THEN 'prior_rth_high'
        WHEN a.message ILIKE '%prior rth low%' OR a.message ILIKE '%prev rth low%' THEN 'prior_rth_low'
        WHEN a.message ILIKE '%prior halfback%' OR a.message ILIKE '%prev halfback%' THEN 'prior_halfback'
        WHEN a.message ILIKE '%developing halfback%' THEN 'developing_halfback'
        WHEN a.message ILIKE '%on high%' THEN 'on_high'
        WHEN a.message ILIKE '%on low%' THEN 'on_low'

        -- VWAPs (check specific types first)
        WHEN a.message ILIKE '%weekly vwap%' THEN 'weekly_vwap'
        WHEN a.message ILIKE '%2d vwap%' THEN '2d_vwap'
        WHEN a.message ILIKE '%3d vwap%' THEN '3d_vwap'
        WHEN a.message ILIKE '%daily vwap%' OR a.message ILIKE '%1d vwap%' THEN 'daily_vwap'
        WHEN a.message ILIKE '%rolling vwap%' THEN 'rolling_vwap'
        WHEN a.message ILIKE '%vwap%' THEN 'vwap'

        -- Market profile levels
        WHEN a.message ILIKE '%poc%' THEN 'poc'
        WHEN a.message ILIKE '%vah%' THEN 'vah'
        WHEN a.message ILIKE '%val%' THEN 'val'

        -- Intraday moving averages
        WHEN a.message ILIKE '%1m 200 sma%' THEN '1m_200_sma'
        WHEN a.message ILIKE '%1m 50 sma%' THEN '1m_50_sma'
        WHEN a.message ILIKE '%5m 8 ema%' THEN '5m_8_ema'
        WHEN a.message ILIKE '%5m 21 ema%' THEN '5m_21_ema'

        -- Daily moving averages (check specific first)
        WHEN a.message ILIKE '%daily 200 ema%' OR a.message ILIKE '%200d ema%' OR a.message ILIKE '%200d sma%' THEN 'daily_200_ema'
        WHEN a.message ILIKE '%daily 50 ema%' OR a.message ILIKE '%50d ema%' OR a.message ILIKE '%50d sma%' THEN 'daily_50_ema'
        WHEN a.message ILIKE '%daily 21 ema%' OR a.message ILIKE '%21d ema%' THEN 'daily_21_ema'
        WHEN a.message ILIKE '%daily 8 ema%' OR a.message ILIKE '%8d ema%' THEN 'daily_8_ema'

        ELSE 'unknown'
    END as level_name,

    -- Use price from alert as both level_price and current_price
    COALESCE(a.price, 0) as level_price,
    COALESCE(a.price, 0) as current_price,

    -- Distance is 0 for cross/proximity events
    0.0 as distance,

    -- Determine proximity type from message
    CASE
        WHEN a.message ILIKE '%cross%' THEN 'cross'
        WHEN a.message ILIKE '%broke%' OR a.message ILIKE '%break%' THEN 'break'
        WHEN a.message ILIKE '%reclaim%' THEN 'reclaim'
        WHEN a.message ILIKE '%approach%' THEN 'near'
        WHEN a.message ILIKE '%above%' THEN 'above'
        WHEN a.message ILIKE '%below%' THEN 'below'
        ELSE 'near'
    END as proximity_type,

    a.message,
    NULL as icons

FROM alerts a
WHERE a.confidence_id IS NULL
  AND NOT EXISTS (
      SELECT 1 FROM level_alerts la WHERE la.id = a.id
  )
  -- Exclude alerts with unknown/unidentifiable source (manual TV alerts, etc.)
  AND (
      a.source IS NOT NULL AND a.source != '' AND a.source != 'unknown'
      OR a.message ILIKE '%golden cross%' OR a.message ILIKE '%death cross%'
      OR a.message ILIKE '%1m%sma%' OR a.message ILIKE '%5m%ema%'
      OR a.message ILIKE '%daily%ema%' OR a.message ILIKE '%d ema%' OR a.message ILIKE '%d sma%'
      OR a.message ILIKE '%settlement%' OR a.message ILIKE '%halfback%' OR a.message ILIKE '%prior rth%'
      OR a.message ILIKE '%vwap%' OR a.message ILIKE '%poc%' OR a.message ILIKE '%vah%' OR a.message ILIKE '%val%'
  );

COMMENT ON COLUMN level_alerts.source IS 'Source indicator: MA (Moving Averages), KDL (Key Daily Levels), MPL (Market Profile Levels), etc.';
