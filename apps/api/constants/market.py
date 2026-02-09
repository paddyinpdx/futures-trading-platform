"""
Market Constants

These are truly static values that never change - they're properties of the market.
Do NOT move these to config or database - they are constants by definition.

Regular trading hours: 6:30 AM - 1:00 PM PT (9:30 AM - 4:00 PM ET).
"""

# All times in Pacific Time (America/Los_Angeles)
TIMEZONE = "America/Los_Angeles"

# Market hours (RTH)
MARKET_OPEN = "06:30"  # 6:30 AM PT = 9:30 AM ET
MARKET_CLOSE = "13:00"  # 1:00 PM PT = 4:00 PM ET

# Extended hours (futures only)
MAINTENANCE_START = "14:15"  # 2:15 PM PT — CME maintenance window start
MAINTENANCE_END = "15:00"  # 3:00 PM PT — CME maintenance window end
EXTENDED_CLOSE_FRIDAY = "17:00"  # 5:00 PM PT — futures close Friday
