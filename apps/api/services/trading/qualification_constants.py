"""
Qualification Constants - Public module for trade alert qualification thresholds.

These constants are used by:
- TradeAlertQualifier (_qualification.py) for qualification logic
- Data availability service for checking data requirements

All values are named clearly for easy configuration changes.
"""


class QualificationConstants:
    """Named constants for trade alert qualification thresholds."""

    # === Default Trade Parameters ===
    DEFAULT_STOP_LOSS_PCT = 30
    DEFAULT_PROFIT_TARGET_PCT = 50

    # === Stop/Target Clamps ===
    # These prevent unreasonable stop loss / profit target values
    MIN_STOP_LOSS_PCT = 10
    MAX_STOP_LOSS_PCT = 50
    MIN_PROFIT_TARGET_PCT = 20
    MAX_PROFIT_TARGET_PCT = 100

    # === Level Context Thresholds ===
    # How close (in points) price must be to a level to consider it relevant
    # Different tickers have different point values, so thresholds vary
    LEVEL_CONTEXT_THRESHOLD = {
        "SPX": 3,  # 3 points for SPX index
        "MES1": 3,  # 3 points for Micro E-mini S&P 500
        "MNQ1": 20,  # 20 points for Micro E-mini Nasdaq (higher volatility)
        "default": 3,
    }
    LEVEL_CONTEXT_RESISTANCE_PENALTY = 0.5
    LEVEL_CONTEXT_MAX_BONUS = 25
    LEVEL_CONTEXT_MAX_PENALTY = -25
    DEFAULT_LEVEL_WEIGHT = 1

    # === Proximity Thresholds ===
    # Max distance (in points) for levels/zones to be considered relevant
    # 300 points is ~4% for MES/ES (S&P 500 futures)
    PROXIMITY_MAX_DISTANCE = 300

    # === Opinion Thresholds ===
    # Opinion score reflects market sentiment strength
    OPINION_PRIME_THRESHOLD = 8.0  # Strong directional sentiment
    OPINION_DEVELOPING_THRESHOLD = 6.0  # Moderate sentiment
    OPINION_WEAK_THRESHOLD = 4.0  # Weak or mixed sentiment

    # === Overextension Thresholds ===
    # Standard deviations from mean - rubber band effect
    OVEREXTENSION_EXTREME = 2.0  # 2σ = very stretched
    OVEREXTENSION_HIGH = 1.5  # 1.5σ = notably stretched

    # === Display Limits ===
    LEVEL_BREAKDOWN_DISPLAY_LIMIT = 5


# Alias for shorter access in code
C = QualificationConstants
