#!/bin/bash
# Enforce canonical API usage for timezone operations and price retrieval.
#
# Timezone: All conversions must go through utils/time.py
#   - to_pt(), now_pt(), today_pt(), session_range_utc(), etc.
#   - No inline pytz.timezone() or .astimezone(PT_TZ) outside canonical modules
#
# Prices: All price reads must go through PriceFetchService
#   - get_continuous_prices(), get_contract_prices()
#   - No direct "FROM prices" SQL outside whitelisted files
#
# WHY: Ad-hoc timezone handling caused circuit breaker resets at midnight instead
# of session boundaries. Bypassing PriceFetchService caused trades to be monitored
# against unadjusted prices across contract rollover boundaries.

set -e

cd "$(dirname "$0")/../../apps/api"

violations=0

# Exclude tests, __pycache__, scripts
EXCLUDE='(__pycache__|\.pyc|^\.\/tests/|/tests/|^\.\/scripts/)'

# =========================================================================
# TIMEZONE CHECKS
# =========================================================================

# Files allowed to construct pytz.timezone() objects:
# - constants/market.py: defines PT_TZ, ET_TZ
# - utils/time.py: canonical time utilities
# - _level_tag.py: ON session helper (uses PT constants internally)
# - Services that store self.tz from system_config at __init__ time:
#   trade_service.py, trade_monitoring_service.py, alert_processing.py,
#   alert_subscriber.py (reads config timezone once)
# - repositories that accept tz as parameter (legacy, being phased out)
# - indicators.py: VWAP anchor uses ET/PT for market hours
# - backtest_export.py: display formatting
TZ_CONSTRUCT_ALLOWED='(constants/market\.py|utils/time\.py|_level_tag\.py|trade_service\.py|trade_monitoring_service\.py|alert_processing\.py|alert_subscriber\.py|repositories/|indicators\.py|backtest_export\.py|context/time\.py)'

# 1. Inline pytz.timezone("...") with hardcoded string (should use PT_TZ/ET_TZ)
#    Only flag when a string literal is passed — pytz.timezone(variable) is OK
matches=$(grep -rnE 'pytz\.timezone\("[^"]+"\)' . 2>/dev/null \
    | grep -vE "$TZ_CONSTRUCT_ALLOWED" \
    | grep -vE "$EXCLUDE" \
    | grep '\.py:' || true)

if [ -n "$matches" ]; then
    echo "❌ Inline pytz.timezone(\"...\") found (use PT_TZ/ET_TZ from constants/market.py):"
    echo "$matches" | sed 's/^/   /'
    violations=1
fi

# =========================================================================
# PRICE RETRIEVAL CHECKS
# =========================================================================

# Files allowed to query the prices table directly:
# - repositories/prices.py: the price repository itself
# - services/price_fetch_service.py: canonical price API (wraps repository)
# - context/time.py: backtester price loading (applies offsets internally)
# - repositories/candles.py: OHLC aggregation from raw prices
# - repositories/contract_rollovers.py: rollover divergence detection
# - repositories/data.py: reset/cleanup operations
# - scripts/: one-off analysis and data loading
PRICE_ALLOWED='(repositories/prices\.py|services/price_fetch_service\.py|context/time\.py|repositories/candles\.py|repositories/contract_rollovers\.py|repositories/data\.py|services/backtesting/backtest_service\.py)'

# 2. Direct "FROM prices" SQL outside whitelisted files
matches=$(grep -rnE 'FROM\s+prices\b' . 2>/dev/null \
    | grep -vE "$PRICE_ALLOWED" \
    | grep -vE "$EXCLUDE" \
    | grep '\.py:' || true)

if [ -n "$matches" ]; then
    echo "❌ Direct 'FROM prices' SQL found (use PriceFetchService):"
    echo "$matches" | sed 's/^/   /'
    violations=1
fi

if [ $violations -eq 1 ]; then
    echo ""
    echo "Fix:"
    echo "  Timezone: Use PT_TZ/ET_TZ constants, or to_pt()/now_pt() from utils/time.py"
    echo "  Prices:   Use PriceFetchService.get_continuous_prices() or get_contract_prices()"
    echo "  Route timezone and price access through the canonical helpers (utils/time.py, PriceFetchService)."
    exit 1
fi

echo "✓ Canonical API usage OK"
exit 0
