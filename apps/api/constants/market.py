"""
Market Constants

These are truly static values that never change - they're properties of the SPX market.
Do NOT move these to config or database - they are constants by definition.

SPX 0DTE options expire at 4:00 PM ET = 1:00 PM PT.
Regular trading hours for SPX are 6:30 AM - 1:00 PM PT.
"""

# All times in Pacific Time (America/Los_Angeles)
TIMEZONE = "America/Los_Angeles"

# Market hours (RTH for SPX 0DTE)
MARKET_OPEN = "06:30"  # 6:30 AM PT = 9:30 AM ET
MARKET_CLOSE = "13:00"  # 1:00 PM PT = 4:00 PM ET (SPX 0DTE expiry)
