"""
Unit tests for the instruments module.

Tests instrument type detection, contract multiplier lookup, and market hours
for stocks vs futures.
"""

from datetime import date, datetime, time

import pytz

from decimal import Decimal

from utils.instruments import (
    derive_pnl_dollars,
    derive_pnl_pct,
    get_contract_multiplier,
    get_instrument_symbol,
    get_instrument_type,
    get_market_status,
    get_rth_session,
    get_trade_pnl_dollars,
    get_valid_tickers,
    is_futures_ticker,
    is_market_open,
    is_stocks_ticker,
    is_trading_day,
    normalize_ticker,
)


class TestGetInstrumentType:
    """Tests for get_instrument_type()."""

    def test_spx_is_stock(self):
        assert get_instrument_type("SPX") == "stock"

    def test_spy_is_stock(self):
        assert get_instrument_type("SPY") == "stock"

    def test_qqq_is_stock(self):
        assert get_instrument_type("QQQ") == "stock"

    def test_mes1_is_future(self):
        assert get_instrument_type("MES") == "future"

    def test_mnq1_is_future(self):
        assert get_instrument_type("MNQ") == "future"

    def test_mes1_with_bang_is_future(self):
        """TradingView sends 'MES!' - should still detect as future."""
        assert get_instrument_type("MES!") == "future"

    def test_mnq1_with_bang_is_future(self):
        assert get_instrument_type("MNQ!") == "future"

    def test_unknown_ticker_is_stock(self):
        """Unknown tickers default to stock."""
        assert get_instrument_type("AAPL") == "stock"
        assert get_instrument_type("TSLA") == "stock"


class TestGetContractMultiplier:
    """Tests for get_contract_multiplier()."""

    def test_spx_multiplier_is_1(self):
        """SPX stocks have 1:1 P&L."""
        assert get_contract_multiplier("SPX") == 1

    def test_spy_multiplier_is_1(self):
        """SPY stocks have 1:1 P&L."""
        assert get_contract_multiplier("SPY") == 1

    def test_qqq_multiplier_is_1(self):
        """QQQ stocks have 1:1 P&L."""
        assert get_contract_multiplier("QQQ") == 1

    def test_mes1_multiplier_is_5(self):
        """MES is $5 per point."""
        assert get_contract_multiplier("MES") == 5

    def test_mnq1_multiplier_is_2(self):
        """MNQ is $2 per point."""
        assert get_contract_multiplier("MNQ") == 2

    def test_mes1_with_bang_multiplier(self):
        assert get_contract_multiplier("MES!") == 5

    def test_stock_multiplier_is_1(self):
        """Stocks default to multiplier of 1."""
        assert get_contract_multiplier("AAPL") == 1


class TestGetInstrumentSymbol:
    """Tests for get_instrument_symbol()."""

    def test_spx_symbol(self):
        assert get_instrument_symbol("SPX") == "$SPX"

    def test_spy_symbol(self):
        assert get_instrument_symbol("SPY") == "SPY"

    def test_qqq_symbol(self):
        assert get_instrument_symbol("QQQ") == "QQQ"

    def test_mes1_symbol(self):
        assert get_instrument_symbol("MES") == "/MES"

    def test_mnq1_symbol(self):
        assert get_instrument_symbol("MNQ") == "/MNQ"

    def test_unknown_ticker_returns_as_is(self):
        assert get_instrument_symbol("AAPL") == "AAPL"


class TestNormalizeTicker:
    """Tests for normalize_ticker()."""

    def test_removes_trailing_bang(self):
        assert normalize_ticker("MES!") == "MES"
        assert normalize_ticker("MNQ!") == "MNQ"

    def test_preserves_ticker_without_bang(self):
        assert normalize_ticker("SPX") == "SPX"
        assert normalize_ticker("MES") == "MES"

    def test_specific_contract_normalizes_to_base(self):
        """Specific contract tickers (e.g., MNQM6) normalize to base ticker."""
        assert normalize_ticker("MNQM6") == "MNQ"
        assert normalize_ticker("MESH26") == "MES"
        assert normalize_ticker("MESU6") == "MES"
        assert normalize_ticker("MNQZ25") == "MNQ"

    def test_specific_contract_with_bang(self):
        """Specific contract tickers with ! suffix normalize correctly."""
        assert normalize_ticker("MNQM2026!") == "MNQ"
        assert normalize_ticker("MESH6!") == "MES"

    def test_non_contract_suffix_passes_through(self):
        """Non-HMUZ suffixes pass through unchanged (not recognized as contracts)."""
        assert normalize_ticker("MESA6") == "MESA6"


class TestIsTickerChecks:
    """Tests for is_futures_ticker() and is_stocks_ticker()."""

    def test_is_futures_ticker_true(self):
        assert is_futures_ticker("MES") is True
        assert is_futures_ticker("MNQ") is True
        assert is_futures_ticker("MES!") is True

    def test_is_futures_ticker_false(self):
        assert is_futures_ticker("SPX") is False
        assert is_futures_ticker("AAPL") is False

    def test_is_stocks_ticker_true(self):
        assert is_stocks_ticker("SPX") is True
        assert is_stocks_ticker("SPY") is True
        assert is_stocks_ticker("QQQ") is True

    def test_is_stocks_ticker_false(self):
        assert is_stocks_ticker("MES") is False
        assert is_stocks_ticker("AAPL") is False


class TestGetValidTickers:
    """Tests for get_valid_tickers()."""

    def test_contains_stocks(self):
        tickers = get_valid_tickers()
        assert "SPX" in tickers
        assert "SPY" in tickers
        assert "QQQ" in tickers

    def test_contains_futures(self):
        tickers = get_valid_tickers()
        assert "MES" in tickers
        assert "MNQ" in tickers


class TestIsTradingDay:
    """Tests for is_trading_day() — date-level trading day checks."""

    def test_saturday_always_closed(self):
        """Saturday is never a trading day, even for futures with extended."""
        sat = date(2026, 1, 3)  # Saturday
        assert is_trading_day(sat, "MES", include_extended=True) == (
            False,
            "Weekend (Saturday)",
        )
        assert is_trading_day(sat, "SPX") == (False, "Weekend (Saturday)")

    def test_sunday_futures_extended_open(self):
        """Sunday is a trading day for futures with include_extended (Globex)."""
        sun = date(2026, 1, 4)  # Sunday
        assert is_trading_day(sun, "MES", include_extended=True) == (True, None)

    def test_sunday_futures_default_closed(self):
        """Sunday is closed for futures without include_extended."""
        sun = date(2026, 1, 4)  # Sunday
        assert is_trading_day(sun, "MES") == (False, "Weekend (Sunday)")

    def test_sunday_stocks_always_closed(self):
        """Sunday is never a trading day for stocks, even with extended."""
        sun = date(2026, 1, 4)  # Sunday
        assert is_trading_day(sun, "SPX", include_extended=True) == (
            False,
            "Weekend (Sunday)",
        )

    def test_weekday_regular(self):
        """Regular weekday is a trading day."""
        mon = date(2026, 1, 5)  # Monday
        assert is_trading_day(mon, "MES") == (True, None)
        assert is_trading_day(mon, "SPX") == (True, None)

    def test_weekday_holiday_stocks_closed(self):
        """Stocks are closed on NYSE holidays (Presidents' Day)."""
        presidents_day = date(2026, 2, 16)  # Monday
        result = is_trading_day(presidents_day, "SPX")
        assert result[0] is False
        assert result[1] is not None  # Has holiday name

    def test_weekday_holiday_futures_default_closed(self):
        """Futures without extended follow NYSE holiday schedule."""
        presidents_day = date(2026, 2, 16)
        result = is_trading_day(presidents_day, "MES")
        assert result[0] is False

    def test_weekday_holiday_futures_extended_open(self):
        """Futures with extended trade on NYSE holidays (CME stays open)."""
        presidents_day = date(2026, 2, 16)
        assert is_trading_day(presidents_day, "MES", include_extended=True) == (
            True,
            None,
        )


class TestIsMarketOpen:
    """Tests for is_market_open()."""

    def _make_datetime(self, year, month, day, hour, minute, tz_str="America/Los_Angeles"):
        """Helper to create timezone-aware datetime."""
        tz = pytz.timezone(tz_str)
        return tz.localize(datetime(year, month, day, hour, minute))

    # Stock market hours tests (weekdays 6:30 AM - 1:00 PM PT)

    def test_stocks_open_during_rth(self):
        """Stocks should be open during RTH."""
        # Monday 10:00 AM PT
        dt = self._make_datetime(2026, 1, 5, 10, 0)
        assert is_market_open("SPX", dt) is True

    def test_stocks_closed_before_open(self):
        """Stocks should be closed before 6:30 AM PT."""
        # Monday 6:00 AM PT
        dt = self._make_datetime(2026, 1, 5, 6, 0)
        assert is_market_open("SPX", dt) is False

    def test_stocks_closed_after_close(self):
        """Stocks should be closed after 1:00 PM PT."""
        # Monday 2:00 PM PT
        dt = self._make_datetime(2026, 1, 5, 14, 0)
        assert is_market_open("SPX", dt) is False

    def test_stocks_closed_weekend(self):
        """Stocks should be closed on weekends."""
        # Saturday 10:00 AM PT
        dt = self._make_datetime(2026, 1, 3, 10, 0)
        assert is_market_open("SPX", dt) is False

    # Futures default behavior: RTH only (same as stocks)

    def test_futures_default_rth_open(self):
        """Futures should be open during RTH by default."""
        # Monday 10:00 AM PT
        dt = self._make_datetime(2026, 1, 5, 10, 0)
        assert is_market_open("MES", dt) is True

    def test_futures_default_closed_before_rth(self):
        """Futures default: closed before RTH (6:30 AM PT)."""
        # Monday 3:00 AM PT
        dt = self._make_datetime(2026, 1, 5, 3, 0)
        assert is_market_open("MES", dt) is False

    def test_futures_default_closed_after_rth(self):
        """Futures default: closed after RTH (1:00 PM PT)."""
        # Monday 2:00 PM PT
        dt = self._make_datetime(2026, 1, 5, 14, 0)
        assert is_market_open("MES", dt) is False

    def test_futures_default_closed_evening(self):
        """Futures default: closed in evening."""
        # Monday 10:00 PM PT
        dt = self._make_datetime(2026, 1, 5, 22, 0)
        assert is_market_open("MES", dt) is False

    def test_futures_closed_saturday(self):
        """Futures should be closed all day Saturday."""
        # Saturday 12:00 PM PT
        dt = self._make_datetime(2026, 1, 3, 12, 0)
        assert is_market_open("MES", dt) is False

    def test_futures_closed_sunday(self):
        """Futures should be closed Sunday (default RTH)."""
        # Sunday 7:00 PM PT
        dt = self._make_datetime(2026, 1, 4, 19, 0)
        assert is_market_open("MES", dt) is False

    def test_futures_ticker_with_bang(self):
        """Should work with TradingView-style tickers."""
        dt = self._make_datetime(2026, 1, 5, 10, 0)
        assert is_market_open("MES!", dt) is True

    def test_uses_current_time_when_none_provided(self):
        """Should use current time when check_time is None."""
        # Just verify it doesn't crash
        result = is_market_open("SPX")
        assert isinstance(result, bool)

    # Extended hours tests (allow_extended_hours=True)

    def test_extended_futures_rth_open(self):
        """Extended: futures during RTH should be allowed."""
        dt = self._make_datetime(2026, 1, 5, 10, 0)
        assert is_market_open("MES", dt, allow_extended_hours=True) is True

    def test_extended_futures_before_maintenance(self):
        """Extended: futures at 14:00 PT should be allowed (before maintenance)."""
        dt = self._make_datetime(2026, 1, 5, 14, 0)
        assert is_market_open("MES", dt, allow_extended_hours=True) is True

    def test_extended_futures_during_maintenance(self):
        """Extended: futures at 14:30 PT should be blocked (maintenance window)."""
        dt = self._make_datetime(2026, 1, 5, 14, 30)
        assert is_market_open("MES", dt, allow_extended_hours=True) is False

    def test_extended_futures_after_maintenance(self):
        """Extended: futures at 15:30 PT should be allowed (post-maintenance)."""
        dt = self._make_datetime(2026, 1, 5, 15, 30)
        assert is_market_open("MES", dt, allow_extended_hours=True) is True

    def test_extended_futures_friday_after_close(self):
        """Extended: futures at 18:00 PT Friday should be blocked (after extended close)."""
        dt = self._make_datetime(2026, 1, 2, 18, 0)
        assert is_market_open("MES", dt, allow_extended_hours=True) is False

    def test_extended_futures_monday_afternoon(self):
        """Extended: futures at 16:00 PT Mon-Thu should be allowed."""
        dt = self._make_datetime(2026, 1, 5, 16, 0)
        assert is_market_open("MES", dt, allow_extended_hours=True) is True

    def test_extended_stocks_always_rth(self):
        """Extended: stocks at 14:00 PT should be blocked (stocks always RTH)."""
        dt = self._make_datetime(2026, 1, 5, 14, 0)
        assert is_market_open("SPX", dt, allow_extended_hours=True) is False

    def test_extended_futures_overnight_session(self):
        """Extended: futures before 6:30 AM PT should be open (overnight Globex)."""
        dt = self._make_datetime(2026, 1, 5, 5, 0)  # Monday 5:00 AM PT
        assert is_market_open("MES", dt, allow_extended_hours=True) is True

    def test_extended_futures_early_morning(self):
        """Extended: futures at 6:09 AM PT should be open (overnight Globex)."""
        dt = self._make_datetime(2026, 1, 6, 6, 9)  # Tuesday 6:09 AM PT
        assert is_market_open("MES", dt, allow_extended_hours=True) is True

    def test_extended_futures_friday_before_close(self):
        """Extended: futures at 16:00 PT Friday should be allowed."""
        dt = self._make_datetime(2026, 1, 2, 16, 0)
        assert is_market_open("MES", dt, allow_extended_hours=True) is True

    def test_extended_futures_saturday_closed(self):
        """Extended: futures closed all day Saturday."""
        dt = self._make_datetime(2026, 1, 3, 10, 0)  # Saturday
        assert is_market_open("MES", dt, allow_extended_hours=True) is False

    def test_extended_futures_sunday_before_open(self):
        """Extended: futures closed Sunday before 3 PM PT (Globex hasn't reopened)."""
        dt = self._make_datetime(2026, 1, 4, 14, 0)  # Sunday 2:00 PM PT
        assert is_market_open("MES", dt, allow_extended_hours=True) is False

    def test_extended_futures_sunday_after_open(self):
        """Extended: futures open Sunday at 3 PM PT (Globex reopens)."""
        dt = self._make_datetime(2026, 1, 4, 15, 30)  # Sunday 3:30 PM PT
        assert is_market_open("MES", dt, allow_extended_hours=True) is True

    def test_extended_futures_midnight(self):
        """Extended: futures at midnight (overnight Globex continuation)."""
        dt = self._make_datetime(2026, 1, 6, 0, 0)  # Tuesday midnight PT
        assert is_market_open("MES", dt, allow_extended_hours=True) is True

    def test_extended_futures_just_before_maintenance(self):
        """Extended: futures at 14:14 PT should still be open (1 min before maintenance)."""
        dt = self._make_datetime(2026, 1, 5, 14, 14)  # Monday 2:14 PM PT
        assert is_market_open("MES", dt, allow_extended_hours=True) is True

    def test_extended_futures_maintenance_boundary_start(self):
        """Extended: futures at exactly 14:15 PT should be blocked (maintenance starts)."""
        dt = self._make_datetime(2026, 1, 5, 14, 15)  # Monday 2:15 PM PT
        assert is_market_open("MES", dt, allow_extended_hours=True) is False

    def test_extended_futures_maintenance_boundary_end(self):
        """Extended: futures at exactly 15:00 PT should be open (maintenance ends)."""
        dt = self._make_datetime(2026, 1, 5, 15, 0)  # Monday 3:00 PM PT
        assert is_market_open("MES", dt, allow_extended_hours=True) is True

    def test_extended_stocks_overnight_still_blocked(self):
        """Extended: stocks at 3 AM should be blocked (stocks always RTH)."""
        dt = self._make_datetime(2026, 1, 6, 3, 0)  # Tuesday 3 AM PT
        assert is_market_open("SPX", dt, allow_extended_hours=True) is False

    def test_extended_futures_friday_at_close(self):
        """Extended: futures at exactly 17:00 PT Friday should be blocked."""
        dt = self._make_datetime(2026, 1, 2, 17, 0)  # Friday 5:00 PM PT
        assert is_market_open("MES", dt, allow_extended_hours=True) is False


class TestIsMarketOpenHolidays:
    """Tests for holiday awareness in is_market_open()."""

    def _make_datetime(self, year, month, day, hour, minute, tz_str="America/Los_Angeles"):
        """Helper to create timezone-aware datetime."""
        tz = pytz.timezone(tz_str)
        return tz.localize(datetime(year, month, day, hour, minute))

    def test_stocks_closed_on_presidents_day(self):
        """Stocks should be closed on Presidents' Day (2026-02-16, Monday)."""
        dt = self._make_datetime(2026, 2, 16, 10, 0)  # Monday 10:00 AM PT
        assert is_market_open("SPX", dt) is False

    def test_futures_closed_on_presidents_day(self):
        """Futures (default RTH) should be closed on Presidents' Day."""
        dt = self._make_datetime(2026, 2, 16, 10, 0)  # Monday 10:00 AM PT
        assert is_market_open("MES", dt) is False

    def test_futures_extended_open_on_presidents_day(self):
        """Futures with extended hours trade on Presidents' Day (CME shortened session)."""
        dt = self._make_datetime(2026, 2, 16, 8, 0)  # Presidents' Day, 8:00 AM PT
        assert is_market_open("MES", dt, allow_extended_hours=True) is True

    def test_stocks_open_on_regular_weekday(self):
        """Control: stocks open on a regular Tuesday during RTH."""
        dt = self._make_datetime(2026, 2, 17, 10, 0)  # Tuesday 10:00 AM PT
        assert is_market_open("SPX", dt) is True

    def test_stocks_closed_on_mlk_day(self):
        """Stocks should be closed on MLK Day (2026-01-19, Monday)."""
        dt = self._make_datetime(2026, 1, 19, 10, 0)  # Monday 10:00 AM PT
        assert is_market_open("SPX", dt) is False

    def test_futures_extended_open_on_mlk_day(self):
        """Futures with extended hours trade on MLK Day (CME shortened session)."""
        dt = self._make_datetime(2026, 1, 19, 5, 0)  # Monday 5:00 AM PT (overnight)
        assert is_market_open("MES", dt, allow_extended_hours=True) is True


class TestDerivePnlDollars:
    """Tests for derive_pnl_dollars()."""

    def test_mes1_positive_points(self):
        """MES: 10 pts * 5 multiplier * 2 qty = $100."""
        result = derive_pnl_dollars(10.0, "MES", 2)
        assert result == 100.0

    def test_mes1_negative_points(self):
        """MES: -7.5 pts * 5 multiplier * 1 qty = -$37.50."""
        result = derive_pnl_dollars(-7.5, "MES", 1)
        assert result == -37.5

    def test_mnq1_positive_points(self):
        """MNQ: 20 pts * 2 multiplier * 3 qty = $120."""
        result = derive_pnl_dollars(20.0, "MNQ", 3)
        assert result == 120.0

    def test_spx_stock_multiplier_1(self):
        """SPX: 5 pts * 1 multiplier * 10 qty = $50."""
        result = derive_pnl_dollars(5.0, "SPX", 10)
        assert result == 50.0

    def test_zero_points(self):
        """Zero points = zero dollars."""
        result = derive_pnl_dollars(0.0, "MES", 5)
        assert result == 0.0

    def test_unknown_ticker_uses_multiplier_1(self):
        """Unknown tickers default to multiplier 1."""
        result = derive_pnl_dollars(10.0, "AAPL", 1)
        assert result == 10.0


class TestDerivePnlPct:
    """Tests for derive_pnl_pct()."""

    def test_positive_pnl(self):
        """10 pts on 6000 entry = (10/6000)*100 = 0.1667%."""
        result = derive_pnl_pct(10.0, 6000.0)
        assert abs(result - 0.16667) < 0.001

    def test_negative_pnl(self):
        """Negative points produce negative pct."""
        result = derive_pnl_pct(-5.0, 5000.0)
        assert result == -0.1

    def test_zero_entry_price(self):
        """Zero entry price returns 0.0 to avoid division by zero."""
        result = derive_pnl_pct(10.0, 0.0)
        assert result == 0.0

    def test_zero_points(self):
        """Zero points = 0%."""
        result = derive_pnl_pct(0.0, 6000.0)
        assert result == 0.0


class TestGetTradePnlDollars:
    """Tests for get_trade_pnl_dollars()."""

    def test_mes1_trade(self):
        """MES trade with pnl_points=10, qty=5 -> 10 * 5 * 5 = $250."""
        trade = {
            "pnl_points": Decimal("10.0"),
            "ticker": "MES",
            "initial_quantity": 5,
        }
        result = get_trade_pnl_dollars(trade)
        assert result == 250.0

    def test_mnq1_trade(self):
        """MNQ trade with pnl_points=-8, qty=3 -> -8 * 2 * 3 = -$48."""
        trade = {
            "pnl_points": Decimal("-8.0"),
            "ticker": "MNQ",
            "initial_quantity": 3,
        }
        result = get_trade_pnl_dollars(trade)
        assert result == -48.0

    def test_falls_back_to_quantity(self):
        """Uses quantity if initial_quantity is missing."""
        trade = {
            "pnl_points": Decimal("5.0"),
            "ticker": "MES",
            "quantity": 2,
        }
        result = get_trade_pnl_dollars(trade)
        assert result == 50.0  # 5 * 5 * 2

    def test_defaults_to_qty_1(self):
        """Defaults to quantity 1 if neither initial_quantity nor quantity present."""
        trade = {
            "pnl_points": Decimal("10.0"),
            "ticker": "MES",
        }
        result = get_trade_pnl_dollars(trade)
        assert result == 50.0  # 10 * 5 * 1

    def test_none_pnl_points(self):
        """None pnl_points treated as 0."""
        trade = {
            "pnl_points": None,
            "ticker": "MES",
            "initial_quantity": 5,
        }
        result = get_trade_pnl_dollars(trade)
        assert result == 0.0

    def test_missing_pnl_points(self):
        """Missing pnl_points treated as 0."""
        trade = {
            "ticker": "MES",
            "initial_quantity": 5,
        }
        result = get_trade_pnl_dollars(trade)
        assert result == 0.0

    def test_missing_ticker(self):
        """Missing ticker defaults to multiplier 1."""
        trade = {
            "pnl_points": Decimal("10.0"),
            "initial_quantity": 1,
        }
        result = get_trade_pnl_dollars(trade)
        assert result == 10.0  # 10 * 1 * 1

    def test_prefers_ibkr_truth_when_present(self):
        """When ibkr_truth columns are populated (live IBKR-bound trade),
        broker truth wins over the intent-derived calc."""
        trade = {
            "pnl_points": Decimal("10.0"),  # intent says +$250 for MES x5
            "ticker": "MES",
            "initial_quantity": 5,
            "ibkr_fill_count": 4,
            "ibkr_realized_pnl_dollars": Decimal("231.50"),  # broker says less
        }
        result = get_trade_pnl_dollars(trade)
        assert result == 231.50

    def test_falls_back_to_intent_when_no_fills(self):
        """Backtest / manual SIM trades have ibkr_fill_count=0; use intent."""
        trade = {
            "pnl_points": Decimal("10.0"),
            "ticker": "MES",
            "initial_quantity": 5,
            "ibkr_fill_count": 0,
            "ibkr_realized_pnl_dollars": None,
        }
        result = get_trade_pnl_dollars(trade)
        assert result == 250.0

    def test_falls_back_to_intent_when_commission_pending(self):
        """Freshly-closed trades have fills but realized_pnl is NULL until
        CommissionReport arrives. Use intent until then."""
        trade = {
            "pnl_points": Decimal("10.0"),
            "ticker": "MES",
            "initial_quantity": 5,
            "ibkr_fill_count": 4,
            "ibkr_realized_pnl_dollars": None,
        }
        result = get_trade_pnl_dollars(trade)
        assert result == 250.0


class TestGetMarketStatus:
    """Tests for get_market_status()."""

    def test_returns_all_required_keys(self):
        """get_market_status() must return all MarketStatusResult keys."""
        result = get_market_status("MES")
        assert "is_open" in result
        assert "is_trading_day" in result
        assert "is_fomc_day" in result
        assert "market_open" in result
        assert "market_close" in result
        assert "reason" in result

    def test_is_fomc_day_is_boolean(self):
        """is_fomc_day must be a boolean."""
        result = get_market_status("MES")
        assert isinstance(result["is_fomc_day"], bool)

    def test_is_open_is_boolean(self):
        """is_open must be a boolean."""
        result = get_market_status("MES")
        assert isinstance(result["is_open"], bool)

    def test_is_trading_day_is_boolean(self):
        """is_trading_day must be a boolean."""
        result = get_market_status("MES")
        assert isinstance(result["is_trading_day"], bool)

    def test_works_for_stock_ticker(self):
        """get_market_status() works for stock tickers too."""
        result = get_market_status("SPX")
        assert isinstance(result["is_open"], bool)
        assert isinstance(result["is_fomc_day"], bool)


class TestGetRthSession:
    """Tests for get_rth_session()."""

    def test_regular_trading_day_returns_standard_hours(self):
        """Regular weekday should return 6:30-13:00 PT."""
        # 2026-01-05 is a Monday
        result = get_rth_session(date(2026, 1, 5), "MES")
        assert result is not None
        open_pt, close_pt = result
        assert open_pt == time(6, 30)
        assert close_pt == time(13, 0)

    def test_saturday_returns_none(self):
        """Saturday should return None (no session)."""
        # 2026-01-03 is a Saturday
        result = get_rth_session(date(2026, 1, 3), "MES")
        assert result is None

    def test_sunday_returns_none(self):
        """Sunday should return None (no session)."""
        # 2026-01-04 is a Sunday
        result = get_rth_session(date(2026, 1, 4), "SPX")
        assert result is None

    def test_holiday_returns_none(self):
        """NYSE holidays should return None."""
        # 2025-11-27 is Thanksgiving (known NYSE holiday)
        result = get_rth_session(date(2025, 11, 27), "MES")
        assert result is None

    def test_early_close_day_has_earlier_close(self):
        """Day after Thanksgiving should close earlier than 13:00 PT."""
        # 2025-11-28 is day after Thanksgiving (early close)
        result = get_rth_session(date(2025, 11, 28), "MES")
        assert result is not None
        open_pt, close_pt = result
        assert open_pt == time(6, 30)
        assert close_pt < time(13, 0)  # Closes earlier than standard

    def test_christmas_eve_early_close(self):
        """Christmas Eve should close earlier than 13:00 PT."""
        # 2025-12-24 is Christmas Eve (early close)
        result = get_rth_session(date(2025, 12, 24), "SPX")
        assert result is not None
        _, close_pt = result
        assert close_pt < time(13, 0)

    def test_christmas_day_returns_none(self):
        """Christmas Day should return None (market closed)."""
        # 2025-12-25 is Christmas
        result = get_rth_session(date(2025, 12, 25), "MES")
        assert result is None

    def test_works_with_any_ticker(self):
        """Always uses NYSE calendar regardless of ticker."""
        regular_day = date(2026, 1, 5)  # Monday
        mes_result = get_rth_session(regular_day, "MES")
        spx_result = get_rth_session(regular_day, "SPX")
        assert mes_result == spx_result

    def test_returns_plain_time_objects(self):
        """Returned times should not have tzinfo (plain time objects)."""
        result = get_rth_session(date(2026, 1, 5), "MES")
        assert result is not None
        open_pt, close_pt = result
        assert open_pt.tzinfo is None
        assert close_pt.tzinfo is None
