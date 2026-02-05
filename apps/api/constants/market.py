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
