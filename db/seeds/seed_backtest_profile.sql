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
        "instrument_type": "future",
        "quantity": 10,
        "strike_selection": "ATM"
      },
      "qualification": {
        "min_confidence": 65,
        "alert_types": {
          "reversals": true,
          "death_cross": true,
          "golden_cross": true,
          "orb": false
        },
        "level_context": {
          "threshold": 5,
          "resistance_penalty": 0.5,
          "max_bonus": 25,
          "max_penalty": -25,
          "weights": {
            "prior_rth_high": 10,
            "prior_rth_low": 10,
            "settlement": 8,
            "top_sp1": 8,
            "top_sp2": 8,
            "top_sp3": 8,
            "bottom_sp1": 8,
            "bottom_sp2": 8,
            "bottom_sp3": 8,
            "poc": 6,
            "vwap": 6,
            "vpoc1": 6,
            "vpoc2": 6,
            "vpoc3": 6,
            "vpoc4": 6,
            "on_halfback": 6,
            "prior_halfback": 6,
            "dvw_2d": 6,
            "vah": 4,
            "val": 4,
            "D8EMA": 4,
            "D21EMA": 4,
            "D50EMA": 4,
            "D200EMA": 4,
            "rvw_y": 4,
            "rvw_d": 4,
            "rvw_w": 4,
            "5m200SMA": 4,
            "1m200SMA": 4
          }
        },
        "fvg": {
          "in_zone_bonus": 10
        },
        "time_adjustments": {
          "early_session": -5,
          "early_session_stop_modifier": 5,
          "lunch_session": -5,
          "late_session": -10,
          "unfavorable_stop_modifier": 5,
          "lunch_doldrums_multiplier": 0.85
        },
        "hard_rejections": {
          "bullish_at_resistance_distance": 2,
          "bearish_at_support_distance": 2
        },
        "conditions": {
          "min_volatility_percentile": 25,
          "block_freight_train": true,
          "opinion_boost": {
            "prime": 20,
            "developing": 10,
            "weak": -15
          },
          "overextension_boost": {
            "extreme": 15,
            "high": 10
          },
          "deceleration_boost": 10
        }
      },
      "management": {
        "profit_target_pct": null,
        "stop_loss_pct": 30,
        "max_open_trades": 3,
        "exit_settings": {
          "stop_loss": -10.0
        },
        "breakeven": {
          "enabled": true,
          "trigger_pct": 35,
          "lock_pct": 5
        },
        "trailing": {
          "enabled": false,
          "trigger_pct": 30,
          "trail_pct": 15
        },
        "exit_on_loss_of_ema": {
          "ema": 8,
          "reclaim_minutes": 10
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
