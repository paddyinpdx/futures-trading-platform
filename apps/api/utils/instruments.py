"""
Instrument Configuration

Defines configuration for different tradeable instruments:
- Futures (MES, MNQ): Micro E-mini futures, 23-hour trading
- Stocks/ETFs (SPY, QQQ): Regular trading hours

This module provides helpers to determine instrument type and trading parameters,
including market holiday detection using the pandas_market_calendars library.
"""

from collections.abc import Mapping
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from typing import Optional, TypedDict

import pandas_market_calendars as mcal
import pytz

from constants.market import (
    ET_TZ,
    GLOBEX_FRIDAY_CLOSE,
    GLOBEX_MAINTENANCE_END,
    GLOBEX_MAINTENANCE_START,
    GLOBEX_SUNDAY_OPEN,
    PT_TZ,
    RTH_CLOSE_TIME,
    RTH_OPEN_TIME,
    TIMEZONE_PT,
)
from utils.ticker import normalize_ticker

# Per-date cache for holiday checks in is_market_hours_for_ticker()
# Avoids repeated pandas_market_calendars lookups within the same day
_holiday_cache: dict[tuple[date, str], bool] = {}


class FuturesConfig(TypedDict):
    """Type definition for futures instrument config."""

    symbol: str
    name: str
    contract_multiplier: int
    tick_size: float


class StocksConfig(TypedDict):
    """Type definition for stock/ETF instrument config."""

    symbol: str
    name: str
    contract_multiplier: int


class MarketStatusResult(TypedDict):
    """Type definition for market status response."""

    is_open: bool
    is_trading_day: bool
    is_fomc_day: bool
    market_open: Optional[str]
    market_close: Optional[str]
    reason: Optional[str]


# Futures instrument configuration
FUTURES_CONFIG: dict[str, FuturesConfig] = {
    "MES": {
        "symbol": "/MES",  # CME symbol
        "name": "Micro E-mini S&P 500",
        "contract_multiplier": 5,  # $5 per point
        "tick_size": 0.25,
    },
    "MNQ": {
        "symbol": "/MNQ",  # CME symbol
        "name": "Micro E-mini Nasdaq-100",
        "contract_multiplier": 2,  # $2 per point
        "tick_size": 0.25,
    },
}

# Stock/ETF instrument configuration
STOCKS_CONFIG: dict[str, StocksConfig] = {
    "SPX": {
        "symbol": "$SPX",
        "name": "S&P 500 Index",
        "contract_multiplier": 1,  # Stocks have 1:1 P&L
    },
    "SPY": {
        "symbol": "SPY",
        "name": "SPDR S&P 500 ETF",
        "contract_multiplier": 1,  # Stocks have 1:1 P&L
    },
    "QQQ": {
        "symbol": "QQQ",
        "name": "Invesco QQQ Trust",
        "contract_multiplier": 1,  # Stocks have 1:1 P&L
    },
}

# Allowed position tickers for trading
# Only micro futures are supported. Alerts must match the position ticker.
ALLOWED_POSITION_TICKERS = ["MES", "MNQ"]


def validate_position_ticker(ticker: str) -> None:
    """
    Validate that a ticker is an allowed position ticker.

    Only MES and MNQ are valid position tickers. This simplifies the system:
    - Static session levels are always available for these futures
    - Price feeds and conditions data are reliable for micro contracts
    - Profile validation and health checks only need to handle these tickers

    Args:
        ticker: Ticker to validate (e.g., "MES", "MNQ")

    Raises:
        ValueError: If ticker is not in ALLOWED_POSITION_TICKERS
    """
    normalized = normalize_ticker(ticker)
    if normalized not in ALLOWED_POSITION_TICKERS:
        raise ValueError(
            f"Invalid position ticker: {ticker}. Must be one of {ALLOWED_POSITION_TICKERS}"
        )


def is_allowed_position_ticker(ticker: str) -> bool:
    """Check if a ticker is an allowed position ticker."""
    normalized = normalize_ticker(ticker)
    return normalized in ALLOWED_POSITION_TICKERS


def get_instrument_type(ticker: str) -> str:
    """
    Determine instrument type from ticker.

    Args:
        ticker: Symbol like SPX, SPY, MES, MNQ, QQQ

    Returns:
        'future' for MES/MNQ, 'stock' for SPX/SPY/QQQ and others
    """
    normalized = normalize_ticker(ticker)

    if normalized in FUTURES_CONFIG:
        return "future"

    # Everything else is a stock/ETF
    return "stock"


def get_contract_multiplier(ticker: str) -> int:
    """
    Get contract multiplier for P&L calculation.

    Args:
        ticker: Symbol like SPX, MES

    Returns:
        Contract multiplier (5 for MES, 2 for MNQ, 1 for stocks/ETFs)
    """
    normalized = normalize_ticker(ticker)

    if normalized in FUTURES_CONFIG:
        return FUTURES_CONFIG[normalized]["contract_multiplier"]
    if normalized in STOCKS_CONFIG:
        return STOCKS_CONFIG[normalized]["contract_multiplier"]

    # Default for other stocks
    return 1


def get_instrument_symbol(ticker: str) -> str:
    """
    Get broker symbol for the instrument.

    Args:
        ticker: Internal ticker like MES, SPX

    Returns:
        Broker symbol like /MES, $SPX
    """
    normalized = normalize_ticker(ticker)

    if normalized in FUTURES_CONFIG:
        return FUTURES_CONFIG[normalized]["symbol"]
    if normalized in STOCKS_CONFIG:
        return STOCKS_CONFIG[normalized]["symbol"]

    # Return as-is for other tickers
    return ticker


def is_futures_ticker(ticker: str) -> bool:
    """Check if ticker is a futures contract."""
    return normalize_ticker(ticker) in FUTURES_CONFIG


def get_futures_multiplier(ticker: str) -> int | None:
    """
    Get contract multiplier for a futures ticker.

    Args:
        ticker: Symbol like MES, MNQ

    Returns:
        Contract multiplier (5 for MES, 2 for MNQ) or None if not a futures ticker
    """
    normalized = normalize_ticker(ticker)
    if normalized in FUTURES_CONFIG:
        return FUTURES_CONFIG[normalized]["contract_multiplier"]
    return None


def is_stocks_ticker(ticker: str) -> bool:
    """Check if ticker is a stock/ETF."""
    return normalize_ticker(ticker) in STOCKS_CONFIG


def get_valid_tickers() -> list[str]:
    """Get list of all valid tickers for trading."""
    return list(STOCKS_CONFIG.keys()) + list(FUTURES_CONFIG.keys())


def is_market_hours_for_ticker(
    ticker: str,
    check_time: Optional[datetime] = None,
    timezone: str = TIMEZONE_PT,
    allow_extended_hours: bool = False,
) -> bool:
    """
    Check if market is open for a given ticker.

    Default (allow_extended_hours=False):
        ALL tickers use RTH: 6:30 AM - 1:00 PM PT, Monday-Friday.
        This includes futures — they are restricted to RTH by default.

    Extended (allow_extended_hours=True, futures only):
        Full CME Globex session: nearly 23 hours/day, Mon-Fri.
        Only blocked during maintenance (1415-1500 PT) and after Friday close (1700 PT).
        The overnight session (0000-0630 PT) is included since Globex reopens
        at 1500 PT the previous day and runs continuously.
        No NYSE holiday gating — CME futures trade on most NYSE holidays
        (e.g., Presidents' Day, MLK Day) with shortened sessions.
        Stocks remain RTH-only even with extended hours enabled.

    Args:
        ticker: Symbol like SPX, MES, etc.
        check_time: Optional datetime to check. If None, uses current time.
        timezone: Timezone for hours (default: America/Los_Angeles)
        allow_extended_hours: If True, enable extended futures hours

    Returns:
        True if market is open for this ticker
    """
    tz = pytz.timezone(timezone)
    now = check_time if check_time else datetime.now(tz)

    # Ensure timezone-aware
    if now.tzinfo is None:
        now = tz.localize(now)

    # Convert to PT for all comparisons
    now_pt = now.astimezone(PT_TZ)

    instrument_type = get_instrument_type(ticker)
    weekday = now_pt.weekday()  # Monday=0, Sunday=6
    current_time = now_pt.time()

    if instrument_type == "future" and allow_extended_hours:
        # CME Globex: reopens Sun 1500 PT, runs through overnight to Fri 1700 PT.
        # Only blocked: Saturday, Sunday before 1500 PT, maintenance (1415-1500 PT),
        # and Friday after 1700 PT.
        if weekday == 5:  # Saturday: always closed
            return False
        if weekday == 6:  # Sunday: open from 1500 PT (Globex open)
            return current_time >= GLOBEX_SUNDAY_OPEN
        if GLOBEX_MAINTENANCE_START <= current_time < GLOBEX_MAINTENANCE_END:
            return False
        if weekday == 4 and current_time >= GLOBEX_FRIDAY_CLOSE:
            return False
        return True

    # Weekends: always closed (stocks and default futures)
    if weekday >= 5:
        return False

    # NYSE holiday check — applies to stocks and futures in RTH-only mode.
    # Futures with extended hours are handled above (Globex schedule).
    if weekday < 5:
        today = now_pt.date()
        cache_key = (today, "NYSE")
        if cache_key not in _holiday_cache:
            is_closed, _ = is_market_closed(today, "SPX")
            _holiday_cache[cache_key] = is_closed
            stale = [k for k in _holiday_cache if k[0] != today]
            for k in stale:
                del _holiday_cache[k]
        if _holiday_cache[cache_key]:
            return False

    # Default: RTH for all tickers (including futures)
    return RTH_OPEN_TIME <= current_time < RTH_CLOSE_TIME


# Market calendar configuration
# Stocks (SPX, SPY, QQQ) trade on NYSE schedule
# Futures (MES, MNQ) trade on CME schedule
EXCHANGE_MAP = {
    "SPX": "NYSE",
    "SPY": "NYSE",
    "QQQ": "NYSE",
    "MES": "CME_Equity",
    "MNQ": "CME_Equity",
}


@lru_cache(maxsize=4)
def _get_market_calendar(exchange: str) -> mcal.MarketCalendar:
    """Get a cached market calendar for an exchange."""
    return mcal.get_calendar(exchange)


def is_market_closed(check_date: date, ticker: str) -> tuple[bool, str | None]:
    """
    Check if the market is closed on a given date (weekend or holiday).

    Args:
        check_date: The date to check
        ticker: Symbol like SPX, SPY, MES - determines exchange (NYSE vs CME)

    Returns:
        Tuple of (is_closed: bool, reason: str | None)
        - (True, "Weekend") for Saturday/Sunday
        - (True, "Martin Luther King Jr. Day") for holidays
        - (False, None) for regular trading days
    """
    # Check weekends first (cheapest check)
    if check_date.weekday() >= 5:
        day_name = "Saturday" if check_date.weekday() == 5 else "Sunday"
        return True, f"Weekend ({day_name})"

    # CME futures almost always have evening globex sessions on holidays.
    # Don't block these dates in the date picker — overnight alerts are valid.
    normalized = normalize_ticker(ticker)
    if is_futures_ticker(normalized):
        return False, None
    exchange = EXCHANGE_MAP.get(normalized, "NYSE")

    try:
        calendar = _get_market_calendar(exchange)

        # Get schedule for the specific date
        schedule = calendar.schedule(
            start_date=check_date.isoformat(), end_date=check_date.isoformat()
        )

        # If schedule is empty on a weekday, it's a holiday
        if schedule.empty:
            # Try to get the holiday name
            import pandas as pd

            holiday_name = None

            # Check regular holidays rules (recurring rules like MLK Day)
            # Rules are in calendar.regular_holidays.rules
            if hasattr(calendar.regular_holidays, "rules"):
                for rule in calendar.regular_holidays.rules:
                    try:
                        dates = rule.dates(f"{check_date.year}-01-01", f"{check_date.year}-12-31")
                        if pd.Timestamp(check_date) in dates:
                            holiday_name = rule.name
                            break
                    except Exception:  # noqa: BLE001 - calendar rule check
                        continue

            # Check adhoc holidays if not found in regular
            if not holiday_name:
                adhoc = getattr(calendar, "adhoc_holidays", [])
                if pd.Timestamp(check_date) in [pd.Timestamp(h) for h in adhoc]:
                    holiday_name = "Market Holiday"

            return True, holiday_name or "Market Holiday"

        return False, None

    except Exception:  # noqa: BLE001 - fallback to assume trading day
        # If calendar lookup fails, assume trading day
        return False, None


def get_trading_days(start_date: date, end_date: date, ticker: str) -> list[date]:
    """
    Get list of trading days (non-holiday weekdays) in a date range.

    Args:
        start_date: Start of range
        end_date: End of range
        ticker: Symbol to check holiday schedule for - determines exchange (NYSE vs CME)

    Returns:
        List of dates that are trading days
    """
    normalized = normalize_ticker(ticker)
    exchange = EXCHANGE_MAP.get(normalized, "NYSE")

    try:
        calendar = _get_market_calendar(exchange)
        schedule = calendar.schedule(
            start_date=start_date.isoformat(), end_date=end_date.isoformat()
        )

        # Extract dates from the schedule index
        return [d.date() for d in schedule.index]

    except Exception:  # noqa: BLE001 - fallback to weekday counting
        # Fallback to simple weekday counting
        from datetime import timedelta

        trading_days = []
        current = start_date
        while current <= end_date:
            if current.weekday() < 5:
                trading_days.append(current)
            current = current + timedelta(days=1)
        return trading_days


def count_trading_days(start_date: date, end_date: date, ticker: str) -> int:
    """
    Count trading days (non-holiday weekdays) in a date range.

    Args:
        start_date: Start of range
        end_date: End of range
        ticker: Symbol to check holiday schedule for - determines exchange (NYSE vs CME)

    Returns:
        Number of trading days
    """
    return len(get_trading_days(start_date, end_date, ticker))


def get_most_recent_trading_day(ticker: str, as_of: date | None = None) -> date:
    """
    Get the most recent trading day on or before the given date.

    If as_of is a trading day, returns as_of.
    If as_of is a weekend or holiday, returns the previous trading day.

    Args:
        ticker: Symbol to check holiday schedule for - determines exchange (NYSE vs CME)
        as_of: Date to check (default: today)

    Returns:
        Most recent trading day
    """
    from datetime import timedelta

    if as_of is None:
        as_of = date.today()

    # Check up to 10 days back (covers worst case: Friday holiday + weekend + Thursday holiday)
    for days_back in range(10):
        check_date = as_of - timedelta(days=days_back)
        is_closed, _ = is_market_closed(check_date, ticker)
        if not is_closed:
            return check_date

    # Fallback: shouldn't happen, but return the original date
    return as_of


def get_market_status(ticker: str) -> MarketStatusResult:
    """
    Get comprehensive market status for display and trading decisions.

    This is the SINGLE SOURCE OF TRUTH for market open/closed status.
    Frontend and backend should both use this (frontend via API endpoint).

    Uses pandas_market_calendars for accurate holiday detection.

    Args:
        ticker: Symbol to check - determines exchange hours (NYSE vs CME)

    Returns:
        dict with:
            is_open: bool - is the market open RIGHT NOW
            is_trading_day: bool - is today a trading day (not weekend/holiday)
            market_open: str | None - ISO datetime when market opens/opened today
            market_close: str | None - ISO datetime when market closes/closed today
            reason: str | None - if closed, why (e.g., "Weekend", "Martin Luther King Jr. Day")
    """
    # Get current time in ET (market timezone)
    now_et = datetime.now(ET_TZ)
    today = now_et.date()

    # Check if today is a trading day
    is_closed, reason = is_market_closed(today, ticker)
    is_trading_day = not is_closed

    # Get exchange calendar for market hours
    normalized = normalize_ticker(ticker)
    exchange = EXCHANGE_MAP.get(normalized, "NYSE")

    market_open_dt = None
    market_close_dt = None

    try:
        calendar = _get_market_calendar(exchange)
        now_utc = datetime.now(pytz.UTC)

        if is_trading_day:
            schedule = calendar.schedule(start_date=today.isoformat(), end_date=today.isoformat())

            if not schedule.empty:
                market_open_utc = schedule.iloc[0]["market_open"]
                market_close_utc = schedule.iloc[0]["market_close"]

                market_open_dt = market_open_utc.isoformat()
                market_close_dt = market_close_utc.isoformat()

                is_open = market_open_utc <= now_utc < market_close_utc
            else:
                is_open = False
        else:
            is_open = False

        # For CME futures: if today's session is closed, check if the next
        # Globex session has started.  CME sessions begin at 18:00 ET the
        # evening before the trade date, so after today's 17:00 ET close
        # the next session opens at 18:00 ET the same calendar evening.
        if not is_open and exchange.startswith("CME"):
            tomorrow = today + timedelta(days=1)
            week_ahead = today + timedelta(days=7)
            next_schedule = calendar.schedule(
                start_date=tomorrow.isoformat(), end_date=week_ahead.isoformat()
            )
            if not next_schedule.empty:
                next_open_utc = next_schedule.iloc[0]["market_open"]
                next_close_utc = next_schedule.iloc[0]["market_close"]
                if next_open_utc <= now_utc < next_close_utc:
                    is_open = True
                    is_trading_day = True
                    reason = None
                    market_open_dt = next_open_utc.isoformat()
                    market_close_dt = next_close_utc.isoformat()

    except Exception:  # noqa: BLE001 - fallback to hardcoded hours
        is_open = _check_market_hours_fallback(now_et, ticker)
        market_open_dt = now_et.replace(hour=9, minute=30, second=0, microsecond=0).isoformat()
        market_close_dt = now_et.replace(hour=16, minute=0, second=0, microsecond=0).isoformat()

    from config.loader import load_fomc_dates

    return {
        "is_open": is_open,
        "is_trading_day": is_trading_day,
        "is_fomc_day": today in load_fomc_dates(),
        "market_open": market_open_dt,
        "market_close": market_close_dt,
        "reason": reason,
    }


def get_rth_session(target_date: date, ticker: str) -> tuple[time, time] | None:
    """
    Get RTH session hours in Pacific Time for a given date.

    Returns (open_pt, close_pt) or None if market is closed (holiday).
    Always uses NYSE calendar since all supported tickers are equity-linked
    and the coverage check measures RTH data availability. CME_Equity returns
    globex hours (18:00-17:00), not RTH hours.

    Args:
        target_date: The date to check
        ticker: Ticker symbol (used for normalization, but always checks NYSE)

    Returns:
        Tuple of (open_pt, close_pt) times in Pacific, or None if closed
    """
    # Weekends: no session
    if target_date.weekday() >= 5:
        return None

    try:
        calendar = _get_market_calendar("NYSE")
        schedule = calendar.schedule(
            start_date=target_date.isoformat(), end_date=target_date.isoformat()
        )

        if schedule.empty:
            return None  # Holiday

        # Extract UTC open/close from schedule
        market_open_utc = schedule.iloc[0]["market_open"]
        market_close_utc = schedule.iloc[0]["market_close"]

        # Convert to Pacific Time
        open_pt = market_open_utc.to_pydatetime().astimezone(PT_TZ).timetz()
        close_pt = market_close_utc.to_pydatetime().astimezone(PT_TZ).timetz()

        # Strip tzinfo to return plain time objects (callers work in PT context)
        return (
            time(open_pt.hour, open_pt.minute, open_pt.second),
            time(close_pt.hour, close_pt.minute, close_pt.second),
        )

    except Exception:  # noqa: BLE001 - fallback to standard hours
        # Fallback: assume standard RTH
        return (RTH_OPEN_TIME, RTH_CLOSE_TIME)


def derive_pnl_dollars(pnl_points: float, ticker: str, initial_quantity: int) -> float:
    """Derive P&L in dollars from points, ticker, and quantity.

    pnl_dollars = pnl_points * contract_multiplier * initial_quantity
    """
    return pnl_points * get_contract_multiplier(ticker) * initial_quantity


def derive_pnl_pct(pnl_points: float, entry_price: float) -> float:
    """Derive P&L percentage from points and entry price.

    pnl_pct = (pnl_points / entry_price) * 100
    """
    return (pnl_points / entry_price * 100) if entry_price else 0.0


def get_trade_pnl_dollars(trade: Mapping[str, object]) -> float:
    """Extract pnl_points from a trade row and derive dollars."""
    pnl_points = float(trade.get("pnl_points") or 0)  # type: ignore[arg-type]
    ticker = str(trade.get("ticker") or "")
    init_qty = trade.get("initial_quantity")
    qty = int(init_qty) if init_qty is not None else int(trade.get("quantity") or 1)  # type: ignore[call-overload]
    return derive_pnl_dollars(pnl_points, ticker, qty)


def _check_market_hours_fallback(now_et: datetime, ticker: str) -> bool:
    """
    Fallback market hours check when calendar is unavailable.

    Args:
        now_et: Current time in Eastern timezone
        ticker: Symbol to check

    Returns:
        True if within trading hours
    """
    weekday = now_et.weekday()
    if weekday >= 5:  # Weekend
        return False

    current_time = now_et.time()
    instrument_type = get_instrument_type(ticker)

    if instrument_type == "future":
        # Futures: complex schedule, assume open on weekdays for simplicity
        if weekday == 4:  # Friday closes at 5pm
            return current_time < GLOBEX_FRIDAY_CLOSE
        return True
    else:
        # Stocks: 9:30 AM - 4:00 PM ET
        return time(9, 30) <= current_time < time(16, 0)
