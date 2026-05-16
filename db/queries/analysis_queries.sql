-- Analysis Queries for Signal Qualification Iteration
-- Phase 6: Conditions & Signal Qualification Implementation
--
-- Use these queries to analyze trade outcomes and refine the qualification algorithm

-- ============================================================================
-- Win Rate by Conditions Score
-- ============================================================================
-- Shows how well the conditions opinion score predicts trade outcomes
SELECT
    CASE
        WHEN entry_conditions_score >= 8 THEN 'Prime (8+)'
        WHEN entry_conditions_score >= 6 THEN 'Developing (6-8)'
        WHEN entry_conditions_score >= 4 THEN 'Moderate (4-6)'
        ELSE 'Weak (<4)'
    END as conditions_tier,
    COUNT(*) as total_trades,
    SUM(CASE WHEN outcome = 'hit_target' THEN 1 ELSE 0 END) as wins,
    SUM(CASE WHEN outcome = 'stopped_out' THEN 1 ELSE 0 END) as losses,
    SUM(CASE WHEN outcome = 'breakeven' THEN 1 ELSE 0 END) as breakevens,
    ROUND(100.0 * SUM(CASE WHEN outcome = 'hit_target' THEN 1 ELSE 0 END) / NULLIF(COUNT(*), 0), 1) as win_rate_pct,
    ROUND(AVG(outcome_pnl_pct), 2) as avg_pnl_pct,
    ROUND(AVG(max_favorable_pnl_pct), 2) as avg_peak_pnl_pct,
    ROUND(AVG(max_adverse_pnl_pct), 2) as avg_drawdown_pct
FROM keryx_trades
WHERE outcome IS NOT NULL
  AND entry_conditions_score IS NOT NULL
GROUP BY 1
ORDER BY 1 DESC;

-- ============================================================================
-- Win Rate by Time of Day
-- ============================================================================
-- Identifies which time periods produce the best/worst results
SELECT
    entry_time_of_day,
    COUNT(*) as total_trades,
    SUM(CASE WHEN outcome = 'hit_target' THEN 1 ELSE 0 END) as wins,
    ROUND(100.0 * SUM(CASE WHEN outcome = 'hit_target' THEN 1 ELSE 0 END) / NULLIF(COUNT(*), 0), 1) as win_rate_pct,
    ROUND(AVG(outcome_pnl_pct), 2) as avg_pnl_pct,
    ROUND(AVG(max_favorable_pnl_pct), 2) as avg_peak_pnl_pct
FROM keryx_trades
WHERE outcome IS NOT NULL
  AND entry_time_of_day IS NOT NULL
GROUP BY 1
ORDER BY 4 DESC NULLS LAST;

-- ============================================================================
-- Win Rate by Level Proximity
-- ============================================================================
-- Shows if being near key levels improves outcomes
SELECT
    CASE
        WHEN entry_nearest_level_distance < 5 THEN 'Very Close (<5)'
        WHEN entry_nearest_level_distance < 10 THEN 'Close (5-10)'
        WHEN entry_nearest_level_distance < 20 THEN 'Moderate (10-20)'
        ELSE 'Far (20+)'
    END as level_proximity,
    COUNT(*) as total_trades,
    SUM(CASE WHEN outcome = 'hit_target' THEN 1 ELSE 0 END) as wins,
    ROUND(100.0 * SUM(CASE WHEN outcome = 'hit_target' THEN 1 ELSE 0 END) / NULLIF(COUNT(*), 0), 1) as win_rate_pct,
    ROUND(AVG(outcome_pnl_pct), 2) as avg_pnl_pct
FROM keryx_trades
WHERE outcome IS NOT NULL
  AND entry_nearest_level_distance IS NOT NULL
GROUP BY 1
ORDER BY 4 DESC NULLS LAST;

-- ============================================================================
-- Win Rate by Gap Context
-- ============================================================================
-- Analyzes if trading with/against gaps affects outcomes
SELECT
    CASE
        WHEN entry_gap_context IS NULL THEN 'No Gap'
        WHEN entry_gap_context->>'exists' = 'true' THEN 'Gap Exists (' || (entry_gap_context->>'direction') || ')'
        ELSE 'No Gap'
    END as gap_status,
    COUNT(*) as total_trades,
    SUM(CASE WHEN outcome = 'hit_target' THEN 1 ELSE 0 END) as wins,
    ROUND(100.0 * SUM(CASE WHEN outcome = 'hit_target' THEN 1 ELSE 0 END) / NULLIF(COUNT(*), 0), 1) as win_rate_pct,
    ROUND(AVG(outcome_pnl_pct), 2) as avg_pnl_pct
FROM keryx_trades
WHERE outcome IS NOT NULL
GROUP BY 1
ORDER BY 4 DESC NULLS LAST;

-- ============================================================================
-- Qualification Tag Analysis
-- ============================================================================
-- Shows which qualification factors correlate with wins
WITH tag_analysis AS (
    SELECT
        unnest(string_to_array(tags, ',')) as tag,
        outcome,
        outcome_pnl_pct
    FROM keryx_trades
    WHERE outcome IS NOT NULL
      AND tags IS NOT NULL
      AND tags != ''
)
SELECT
    SUBSTRING(tag FROM 1 FOR POSITION(':' IN tag || ':') - 1) as tag_category,
    COUNT(*) as total_trades,
    SUM(CASE WHEN outcome = 'hit_target' THEN 1 ELSE 0 END) as wins,
    ROUND(100.0 * SUM(CASE WHEN outcome = 'hit_target' THEN 1 ELSE 0 END) / NULLIF(COUNT(*), 0), 1) as win_rate_pct,
    ROUND(AVG(outcome_pnl_pct), 2) as avg_pnl_pct
FROM tag_analysis
GROUP BY 1
HAVING COUNT(*) >= 5  -- Only show tags with at least 5 trades
ORDER BY 4 DESC NULLS LAST;

-- ============================================================================
-- Combined Factor Analysis
-- ============================================================================
-- Multi-dimensional analysis of what makes a winning trade
SELECT
    CASE WHEN entry_conditions_score >= 7 THEN 'Prime' ELSE 'Not Prime' END as conditions,
    entry_time_of_day as time_period,
    CASE WHEN entry_nearest_level_distance < 10 THEN 'Near Level' ELSE 'Far from Level' END as level_proximity,
    COUNT(*) as total_trades,
    SUM(CASE WHEN outcome = 'hit_target' THEN 1 ELSE 0 END) as wins,
    ROUND(100.0 * SUM(CASE WHEN outcome = 'hit_target' THEN 1 ELSE 0 END) / NULLIF(COUNT(*), 0), 1) as win_rate_pct,
    ROUND(AVG(outcome_pnl_pct), 2) as avg_pnl_pct
FROM keryx_trades
WHERE outcome IS NOT NULL
  AND entry_conditions_score IS NOT NULL
  AND entry_time_of_day IS NOT NULL
  AND entry_nearest_level_distance IS NOT NULL
GROUP BY 1, 2, 3
HAVING COUNT(*) >= 3  -- Only show combinations with at least 3 trades
ORDER BY 6 DESC NULLS LAST;

-- ============================================================================
-- Recent Performance Trend
-- ============================================================================
-- Shows if qualification improvements are working over time
SELECT
    DATE(opened_at) as trade_date,
    COUNT(*) as total_trades,
    SUM(CASE WHEN outcome = 'hit_target' THEN 1 ELSE 0 END) as wins,
    ROUND(100.0 * SUM(CASE WHEN outcome = 'hit_target' THEN 1 ELSE 0 END) / NULLIF(COUNT(*), 0), 1) as win_rate_pct,
    ROUND(AVG(outcome_pnl_pct), 2) as avg_pnl_pct,
    ROUND(AVG(entry_conditions_score), 1) as avg_entry_conditions_score
FROM keryx_trades
WHERE outcome IS NOT NULL
  AND opened_at >= CURRENT_DATE - INTERVAL '30 days'
GROUP BY 1
ORDER BY 1 DESC;

-- ============================================================================
-- Blocker Effectiveness
-- ============================================================================
-- Shows how often blockers would have prevented losing trades
WITH blocked_analysis AS (
    SELECT
        *,
        CASE
            WHEN tags LIKE '%blocked:%' THEN 'Blocked'
            ELSE 'Not Blocked'
        END as was_blocked
    FROM keryx_trades
    WHERE outcome IS NOT NULL
)
SELECT
    was_blocked,
    outcome,
    COUNT(*) as count,
    ROUND(AVG(outcome_pnl_pct), 2) as avg_pnl_pct
FROM blocked_analysis
GROUP BY 1, 2
ORDER BY 1, 2;

-- ============================================================================
-- Conditions Metrics Correlation
-- ============================================================================
-- Requires joining with market_conditions table to see which specific metrics matter most
SELECT
    t.outcome,
    COUNT(*) as trades,
    ROUND(AVG(mc.opinion_score), 2) as avg_opinion,
    ROUND(AVG(mc.overextension), 2) as avg_overext,
    ROUND(AVG(mc.volatility_percentile), 1) as avg_vol_pct,
    COUNT(DISTINCT mc.momentum_state) as momentum_states,
    STRING_AGG(DISTINCT mc.momentum_state, ', ') as momentum_states_list
FROM keryx_trades t
JOIN market_conditions mc ON
    mc.ticker = t.ticker
    AND mc.timestamp >= t.opened_at - INTERVAL '5 minutes'
    AND mc.timestamp <= t.opened_at
WHERE t.outcome IS NOT NULL
GROUP BY 1
ORDER BY 1;
