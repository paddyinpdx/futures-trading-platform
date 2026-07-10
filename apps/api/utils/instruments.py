"""
Instrument Configuration

Defines configuration for different tradeable instruments:
- Futures (MES, MNQ): Micro E-mini futures, 23-hour trading
- Stocks/ETFs (SPY, QQQ): Regular trading hours

This module provides helpers to determine instrument type and trading parameters,
including market holiday detection using the pandas_market_calendars library.
"""

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from typing import TYPE_CHECKING, Optional, TypedDict

if TYPE_CHECKING:
    from domain.types import TradeExitRow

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
)
from utils.ticker import normalize_ticker
from utils.time import now_pt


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


FUTURES_CONFIG: dict[str, FuturesConfig] = {
    "MES": {
        "symbol": "/MES",
        "name": "Micro E-mini S&P 500",
        "contract_multiplier": 5,  # $5 per point
        "tick_size": 0.25,
    },
    "MNQ": {
        "symbol": "/MNQ",
        "name": "Micro E-mini Nasdaq-100",
        "contract_multiplier": 2,  # $2 per point
        "tick_size": 0.25,
    },
}

STOCKS_CONFIG: dict[str, StocksConfig] = {
    "SPX": {
        "symbol": "$SPX",
        "name": "S&P 500 Index",
        "contract_multiplier": 1,
    },
    "SPY": {
        "symbol": "SPY",
        "name": "SPDR S&P 500 ETF",
        "contract_multiplier": 1,
    },
    "QQQ": {
        "symbol": "QQQ",
        "name": "Invesco QQQ Trust",
        "contract_multiplier": 1,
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


def get_tick_size(ticker: str) -> float | None:
    """Get tick size for a futures ticker, or None for stocks."""
    normalized = normalize_ticker(ticker)
    if normalized in FUTURES_CONFIG:
        return FUTURES_CONFIG[normalized]["tick_size"]
    return None


def round_to_tick(price: float, tick_size: float) -> float:
    """Round a price to the nearest tick increment."""
    return round(round(price / tick_size) * tick_size, 10)


def round_price_for_ticker(price: float, ticker: str) -> float:
    """Round price to nearest tick size for the ticker. No-op for stocks/unknown."""
    tick = get_tick_size(ticker)
    if tick is None:
        return price
    return round_to_tick(price, tick)


def is_futures_ticker(ticker: str) -> bool:
    """Check if ticker is a futures contract."""
    return normalize_ticker(ticker) in FUTURES_CONFIG


def is_nq_family(ticker: str) -> bool:
    """NQ/MNQ vs the ES family. Thresholds tuned in NQ points scale down for ES."""
    return "NQ" in ticker.upper()


def point_scale(ticker: str) -> float:
    """Per-instrument point-distance scale relative to NQ. Point-based thresholds
    (proximity, cooldown, cross re-arm) are tuned in NQ points; ES/MES move ~0.4× as
    many points for the same dollar move, so scale them down. NQ-family = 1.0."""
    return 1.0 if is_nq_family(ticker) else 0.4


GAP_FILL_TOLERANCE_NQ_PTS = 5.0


def gap_fill_tolerance(ticker: str) -> float:
    """How close price must come to `gaps.fill_price` to count the gap as filled.

    An exact touch is the wrong test: a gap that trades to within a tick of its level
    and turns has filled in every sense that matters to a trader, but would read as
    open forever. 5 MNQ pts, scaling to 2 on MES.
    """
    return GAP_FILL_TOLERANCE_NQ_PTS * point_scale(ticker)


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


@lru_cache(maxsize=64)
def is_trading_day(
    check_date: date, ticker: str, include_extended: bool = False
) -> tuple[bool, str | None]:
    """
    Single source of truth for date-level trading day checks.

    Args:
        check_date: The date to check
        ticker: Symbol like SPX, MES — determines exchange rules
        include_extended: If True and ticker is futures, Sunday counts as a
            trading day (Globex opens 3 PM PT) and weekday holidays are open.

    Returns:
        Tuple of (is_trading_day, reason_if_not).
        - (True, None) for valid trading days
        - (False, "Weekend (Saturday)") etc. for non-trading days
    """
    if check_date.weekday() == 5:
        return False, "Weekend (Saturday)"

    if check_date.weekday() == 6:
        if is_futures_ticker(ticker) and include_extended:
            return True, None
        return False, "Weekend (Sunday)"

    # Weekday + futures + extended → always open (CME trades most holidays)
    if is_futures_ticker(ticker) and include_extended:
        return True, None

    # Weekday without extended → check NYSE calendar for holidays
    # Both stocks and futures in RTH mode follow NYSE schedule
    try:
        calendar = _get_market_calendar("NYSE")
        schedule = calendar.schedule(
            start_date=check_date.isoformat(), end_date=check_date.isoformat()
        )

        if schedule.empty:
            # Weekday with no schedule → holiday
            import pandas as pd

            holiday_name = None

            if hasattr(calendar.regular_holidays, "rules"):
                for rule in calendar.regular_holidays.rules:
                    try:
                        dates = rule.dates(f"{check_date.year}-01-01", f"{check_date.year}-12-31")
                        if pd.Timestamp(check_date) in dates:
                            holiday_name = rule.name
                            break
                    except Exception:  # noqa: BLE001 - calendar rule check
                        continue

            if not holiday_name:
                adhoc = getattr(calendar, "adhoc_holidays", [])
                if pd.Timestamp(check_date) in [pd.Timestamp(h) for h in adhoc]:
                    holiday_name = "Market Holiday"

            return False, holiday_name or "Market Holiday"

        return True, None

    except Exception:  # noqa: BLE001 - fallback to assume trading day
        return True, None


def is_market_open(
    ticker: str,
    check_time: datetime | None = None,
    allow_extended_hours: bool = False,
) -> bool:
    """
    Check if market is open for a given ticker at a specific time.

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
        allow_extended_hours: If True, enable extended futures hours

    Returns:
        True if market is open for this ticker
    """
    # Local fake-broker sim (KERYX_FAKE_BROKER=1) must be drivable at any wall-clock
    # time, so a live "now" query reports the market open. Only the no-check_time path
    # is short-circuited: explicit-time callers (backtester, unit tests) keep real
    # behavior. Inert in prod, which never sets this env var.
    if check_time is None and os.environ.get("KERYX_FAKE_BROKER") == "1":
        return True

    now = check_time if check_time else now_pt()

    # Ensure timezone-aware
    if now.tzinfo is None:
        now = PT_TZ.localize(now)

    # Convert to PT for all comparisons
    pt_now = now.astimezone(PT_TZ)

    instrument_type = get_instrument_type(ticker)
    weekday = pt_now.weekday()  # Monday=0, Sunday=6
    current_time = pt_now.time()

    if instrument_type == "future" and allow_extended_hours:
        # CME Globex: reopens Sun 1500 PT, runs through overnight to Fri 1700 PT.
        # Only blocked: Saturday, Sunday before 1500 PT, maintenance (1415-1500 PT),
        # and Friday after 1700 PT.
        if weekday == 5:
            return False
        if weekday == 6:
            return current_time >= GLOBEX_SUNDAY_OPEN
        if GLOBEX_MAINTENANCE_START <= current_time < GLOBEX_MAINTENANCE_END:
            return False
        if weekday == 4 and current_time >= GLOBEX_FRIDAY_CLOSE:
            return False
        return True

    if weekday >= 5:
        return False

    # NYSE holiday check — applies to stocks and futures in RTH-only mode.
    # Futures with extended hours are handled above (Globex schedule).
    # is_trading_day is lru_cached, so no need for manual caching.
    is_tday, _ = is_trading_day(pt_now.date(), ticker, include_extended=False)
    if not is_tday:
        return False

    # Default: RTH for all tickers (including futures)
    return RTH_OPEN_TIME <= current_time < RTH_CLOSE_TIME


# Deprecated alias — use is_market_open() for new code
is_market_hours_for_ticker = is_market_open


@lru_cache(maxsize=4)
def _get_market_calendar(exchange: str) -> mcal.MarketCalendar:
    """Get a cached market calendar for an exchange."""
    return mcal.get_calendar(exchange)


def get_trading_days(
    start_date: date, end_date: date, ticker: str, include_extended: bool = False
) -> list[date]:
    """
    Get list of trading days in a date range using is_trading_day().

    Args:
        start_date: Start of range
        end_date: End of range
        ticker: Symbol to check trading schedule for
        include_extended: If True and futures, include Sundays

    Returns:
        List of dates that are trading days
    """
    trading_days = []
    current = start_date
    while current <= end_date:
        if is_trading_day(current, ticker, include_extended)[0]:
            trading_days.append(current)
        current = current + timedelta(days=1)
    return trading_days


def get_most_recent_trading_day(
    ticker: str, as_of: date | None = None, include_extended: bool = False
) -> date:
    """
    Get the most recent trading day on or before the given date.

    If as_of is a trading day, returns as_of.
    If as_of is a weekend or holiday, returns the previous trading day.

    Args:
        ticker: Symbol to check holiday schedule for
        as_of: Date to check (default: today)
        include_extended: If True and futures, Sunday counts as trading day

    Returns:
        Most recent trading day
    """
    if as_of is None:
        as_of = date.today()

    # Check up to 10 days back (covers worst case: Friday holiday + weekend + Thursday holiday)
    for days_back in range(10):
        check_date = as_of - timedelta(days=days_back)
        is_tday, _ = is_trading_day(check_date, ticker, include_extended)
        if is_tday:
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

    # Check if today is a trading day — for futures, include extended so
    # Sunday afternoon correctly shows as a trading day.
    include_ext = is_futures_ticker(ticker)
    is_tday, reason = is_trading_day(today, ticker, include_extended=include_ext)

    exchange = "CME_Equity" if is_futures_ticker(ticker) else "NYSE"

    market_open_dt = None
    market_close_dt = None

    try:
        calendar = _get_market_calendar(exchange)
        now_utc = datetime.now(pytz.UTC)

        if is_tday:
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
                    is_tday = True
                    reason = None
                    market_open_dt = next_open_utc.isoformat()
                    market_close_dt = next_close_utc.isoformat()

    except Exception:  # noqa: BLE001 - fallback to hardcoded hours
        is_open = _check_market_hours_fallback(now_et, ticker)
        market_open_dt = now_et.replace(hour=9, minute=30, second=0, microsecond=0).isoformat()
        market_close_dt = now_et.replace(hour=16, minute=0, second=0, microsecond=0).isoformat()

    from config.loader import FOMC_DATES_2026

    return {
        "is_open": is_open,
        "is_trading_day": is_tday,
        "is_fomc_day": today in FOMC_DATES_2026,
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
    """Get realized P&L in dollars for a closed trade.

    Prefers broker truth (`ibkr_executions.realized_pnl` summed via the
    `ibkr_truth` LATERAL in `_TRADE_SELECT`) when present AND complete. Falls
    back to `pnl_points × multiplier × qty` for backtest / manual / pre-
    CommissionReport trades, and when `ibkr_pnl_incomplete` signals a dropped
    CommissionReport on a closing fill (which would make the broker SUM
    understate P&L — see prod trade cc593d7c, 2026-06-04).
    """
    fill_count = trade.get("ibkr_fill_count")
    realized = trade.get("ibkr_realized_pnl_dollars")
    incomplete = bool(trade.get("ibkr_pnl_incomplete"))
    if fill_count and realized is not None and not incomplete:
        return float(realized)  # type: ignore[arg-type]
    pnl_points = float(trade.get("pnl_points") or 0)  # type: ignore[arg-type]
    ticker = str(trade.get("ticker") or "")
    init_qty = trade.get("initial_quantity")
    qty = int(init_qty) if init_qty is not None else int(trade.get("quantity") or 1)  # type: ignore[call-overload]
    return derive_pnl_dollars(pnl_points, ticker, qty)


@dataclass(frozen=True, slots=True)
class OpenTradePnl:
    """Computed P&L fields for an open trade at a given price."""

    price_diff: float
    pnl_pct: float
    unrealized_dollars: float
    realized_dollars: float
    total_dollars: float
    peak_pnl_pts: float
    peak_pnl_dollars: float
    max_drawdown_pts: float
    max_drawdown_dollars: float


def compute_open_trade_pnl(
    entry_price: float,
    current_price: float,
    direction: str,
    ticker: str,
    remaining_qty: int,
    partial_exits: Sequence["TradeExitRow"],
    peak_pnl_pts: float = 0.0,
    max_drawdown_pts: float = 0.0,
) -> OpenTradePnl:
    """Single source of truth for open trade P&L computation."""
    multiplier = get_contract_multiplier(ticker)

    price_diff = current_price - entry_price
    if direction in ("short", "bearish"):
        price_diff = -price_diff

    pnl_pct = derive_pnl_pct(price_diff, entry_price)
    unrealized = price_diff * multiplier * remaining_qty
    realized = sum(float(e["pnl_points"]) * multiplier * e["quantity"] for e in partial_exits)

    if price_diff > peak_pnl_pts:
        peak_pnl_pts = price_diff

    return OpenTradePnl(
        price_diff=price_diff,
        pnl_pct=pnl_pct,
        unrealized_dollars=unrealized,
        realized_dollars=realized,
        total_dollars=realized + unrealized,
        peak_pnl_pts=peak_pnl_pts,
        peak_pnl_dollars=peak_pnl_pts * multiplier * remaining_qty,
        max_drawdown_pts=max_drawdown_pts,
        max_drawdown_dollars=max_drawdown_pts * multiplier * remaining_qty,
    )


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
    if weekday >= 5:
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
