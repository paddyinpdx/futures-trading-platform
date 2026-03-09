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
        "ticker": "MES",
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
        "max_open_contracts_rth": 6,
        "daily_loss_limit": 400,
        "exit_settings": {
          "stop_loss_points": 10.0,
          "take_profit": {
            "min_level_distance_points": 20.0,
            "key_level": {"enabled": true, "quantity": 1},
            "remainder": {"enabled": true, "points": 40.0},
            "tighter_stop": {"enabled": true, "stop_points": 5.0, "trigger_points": 15.0}
          },
          "ema_exit": {
            "enabled": true,
            "timeframe": "5m",
            "period": 8,
            "reclaim_minutes": 10,
            "loss_buffer_points": 3.0
          }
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
