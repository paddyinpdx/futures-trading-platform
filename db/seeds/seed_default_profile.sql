-- ============================================================================
-- SEED DEFAULT TRADING PROFILE
-- ============================================================================
-- Creates the immutable DEFAULT profile from system.yml values.
--
-- Usage:
--   docker exec -i keryx-postgres psql -U keryx -d keryx < db/seeds/seed_default_profile.sql
--
-- Note: This is idempotent - will not fail if DEFAULT already exists.
-- ============================================================================

-- Insert DEFAULT profile (or do nothing if it exists)
INSERT INTO trading_profiles (name, settings, is_active, is_system, description)
VALUES (
    'DEFAULT',
    '{
      "position": {
        "ticker": "MES1",
        "quantity": 10
      },
      "qualification": {
        "alert_types": {
          "rev": true,
          "mac": true,
          "orb": false,
          "hls": {"enabled": true}
        }
      },
      "management": {
        "max_open_trades": 3,
        "daily_loss_limit": null,
        "last_entry_time": "12:50",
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
    true,   -- is_active (DEFAULT starts as the active profile)
    true,   -- is_system (cannot be modified or deleted)
    'System default profile based on runner mode. Cannot be deleted.'
)
ON CONFLICT (name) DO NOTHING;

-- Verify insertion
SELECT name, is_active, is_system, description
FROM trading_profiles
WHERE name = 'DEFAULT';
