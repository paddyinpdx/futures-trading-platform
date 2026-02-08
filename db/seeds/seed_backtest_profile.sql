-- ============================================================================
-- SEED BACKTEST TRADING PROFILE
-- ============================================================================
-- Creates the BACKTEST profile as a duplicate of DEFAULT for backtesting.
-- This profile can be modified by users for experimentation.
--
-- Usage:
--   docker exec -i keryx-postgres psql -U keryx -d keryx < db/seeds/seed_backtest_profile.sql
--
-- Note: This is idempotent - will not fail if BACKTEST already exists.
-- ============================================================================

-- Insert BACKTEST profile (or do nothing if it exists)
INSERT INTO trading_profiles (name, settings, is_active, is_system, description)
VALUES (
    'BACKTEST',
    '{
      "position": {
        "ticker": "MES1",
        "quantity": 10
      },
      "qualification": {
        "alert_types": {
          "rev": true,
          "mac": true,
          "orb": false
        }
      },
      "management": {
        "max_open_trades": 3,
        "daily_loss_limit": 400,
        "exit_settings": {
          "stop_loss_points": 10.0,
          "breakeven": {
            "enabled": true,
            "trigger_type": "points",
            "trigger_value": 35.0
          },
          "trailing": {
            "enabled": false,
            "trigger_points": 10,
            "trail_points": 5
          },
          "ema_exit": {
            "enabled": true,
            "timeframe": "5m",
            "period": 8,
            "reclaim_minutes": 10,
            "loss_buffer_points": 3.0
          }
        },
        "eod_risk_close": {
          "enabled": true,
          "minutes_before_close": 1,
          "min_itm_points": 5.0
        }
      }
    }'::jsonb,
    false,  -- is_active (BACKTEST is not the active profile by default)
    false,  -- is_system (user can modify this profile)
    'Dedicated profile for backtesting experiments. Modify freely without affecting live trading.'
)
ON CONFLICT (name) DO NOTHING;

-- Verify insertion
SELECT name, is_active, is_system, description
FROM trading_profiles
WHERE name = 'BACKTEST';
