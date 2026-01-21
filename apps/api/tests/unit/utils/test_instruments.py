"""
Unit tests for the instruments module.

Tests instrument type detection, contract multiplier lookup, and market hours
for stocks vs futures.
"""

from datetime import datetime

import pytz

from utils.instruments import (
    get_contract_multiplier,
    get_instrument_symbol,
    get_instrument_type,
    get_valid_tickers,
    is_futures_ticker,
    is_market_hours_for_ticker,
    is_stocks_ticker,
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
        assert get_instrument_type("MES1") == "future"

    def test_mnq1_is_future(self):
        assert get_instrument_type("MNQ1") == "future"

    def test_mes1_with_bang_is_future(self):
        """TradingView sends 'MES1!' - should still detect as future."""
        assert get_instrument_type("MES1!") == "future"

    def test_mnq1_with_bang_is_future(self):
        assert get_instrument_type("MNQ1!") == "future"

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
        assert get_contract_multiplier("MES1") == 5

    def test_mnq1_multiplier_is_2(self):
        """MNQ is $2 per point."""
        assert get_contract_multiplier("MNQ1") == 2

    def test_mes1_with_bang_multiplier(self):
        assert get_contract_multiplier("MES1!") == 5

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
        assert get_instrument_symbol("MES1") == "/MES"

    def test_mnq1_symbol(self):
        assert get_instrument_symbol("MNQ1") == "/MNQ"

    def test_unknown_ticker_returns_as_is(self):
        assert get_instrument_symbol("AAPL") == "AAPL"


class TestNormalizeTicker:
    """Tests for normalize_ticker()."""

    def test_removes_trailing_bang(self):
        assert normalize_ticker("MES1!") == "MES1"
        assert normalize_ticker("MNQ1!") == "MNQ1"

    def test_preserves_ticker_without_bang(self):
        assert normalize_ticker("SPX") == "SPX"
        assert normalize_ticker("MES1") == "MES1"


class TestIsTickerChecks:
    """Tests for is_futures_ticker() and is_stocks_ticker()."""

    def test_is_futures_ticker_true(self):
        assert is_futures_ticker("MES1") is True
        assert is_futures_ticker("MNQ1") is True
        assert is_futures_ticker("MES1!") is True

    def test_is_futures_ticker_false(self):
        assert is_futures_ticker("SPX") is False
        assert is_futures_ticker("AAPL") is False

    def test_is_stocks_ticker_true(self):
        assert is_stocks_ticker("SPX") is True
        assert is_stocks_ticker("SPY") is True
        assert is_stocks_ticker("QQQ") is True

    def test_is_stocks_ticker_false(self):
        assert is_stocks_ticker("MES1") is False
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
        assert "MES1" in tickers
        assert "MNQ1" in tickers


class TestIsMarketHoursForTicker:
    """Tests for is_market_hours_for_ticker()."""

    def _make_datetime(self, year, month, day, hour, minute, tz_str="America/Los_Angeles"):
        """Helper to create timezone-aware datetime."""
        tz = pytz.timezone(tz_str)
        return tz.localize(datetime(year, month, day, hour, minute))

    # Stock market hours tests (weekdays 6:30 AM - 1:00 PM PT)

    def test_stocks_open_during_rth(self):
        """Stocks should be open during RTH."""
        # Monday 10:00 AM PT
        dt = self._make_datetime(2026, 1, 5, 10, 0)
        assert is_market_hours_for_ticker("SPX", dt) is True

    def test_stocks_closed_before_open(self):
        """Stocks should be closed before 6:30 AM PT."""
        # Monday 6:00 AM PT
        dt = self._make_datetime(2026, 1, 5, 6, 0)
        assert is_market_hours_for_ticker("SPX", dt) is False

    def test_stocks_closed_after_close(self):
        """Stocks should be closed after 1:00 PM PT."""
        # Monday 2:00 PM PT
        dt = self._make_datetime(2026, 1, 5, 14, 0)
        assert is_market_hours_for_ticker("SPX", dt) is False

    def test_stocks_closed_weekend(self):
        """Stocks should be closed on weekends."""
        # Saturday 10:00 AM PT
        dt = self._make_datetime(2026, 1, 3, 10, 0)
        assert is_market_hours_for_ticker("SPX", dt) is False

    # Futures market hours tests (23 hours: Sun 6pm PT - Fri 5pm PT)

    def test_futures_open_monday_morning(self):
        """Futures should be open Monday morning."""
        # Monday 3:00 AM PT (24 hour trading)
        dt = self._make_datetime(2026, 1, 5, 3, 0)
        assert is_market_hours_for_ticker("MES1", dt) is True

    def test_futures_open_monday_evening(self):
        """Futures should be open Monday evening."""
        # Monday 10:00 PM PT
        dt = self._make_datetime(2026, 1, 5, 22, 0)
        assert is_market_hours_for_ticker("MES1", dt) is True

    def test_futures_closed_saturday(self):
        """Futures should be closed all day Saturday."""
        # Saturday 12:00 PM PT
        dt = self._make_datetime(2026, 1, 3, 12, 0)
        assert is_market_hours_for_ticker("MES1", dt) is False

    def test_futures_closed_sunday_before_open(self):
        """Futures should be closed Sunday before 6pm PT."""
        # Sunday 3:00 PM PT
        dt = self._make_datetime(2026, 1, 4, 15, 0)
        assert is_market_hours_for_ticker("MES1", dt) is False

    def test_futures_open_sunday_after_6pm(self):
        """Futures should be open Sunday after 6pm PT."""
        # Sunday 7:00 PM PT
        dt = self._make_datetime(2026, 1, 4, 19, 0)
        assert is_market_hours_for_ticker("MES1", dt) is True

    def test_futures_open_friday_before_5pm(self):
        """Futures should be open Friday before 5pm PT."""
        # Friday 4:00 PM PT
        dt = self._make_datetime(2026, 1, 2, 16, 0)
        assert is_market_hours_for_ticker("MES1", dt) is True

    def test_futures_closed_friday_after_5pm(self):
        """Futures should be closed Friday after 5pm PT."""
        # Friday 6:00 PM PT
        dt = self._make_datetime(2026, 1, 2, 18, 0)
        assert is_market_hours_for_ticker("MES1", dt) is False

    def test_futures_ticker_with_bang(self):
        """Should work with TradingView-style tickers."""
        dt = self._make_datetime(2026, 1, 5, 10, 0)
        assert is_market_hours_for_ticker("MES1!", dt) is True

    def test_uses_current_time_when_none_provided(self):
        """Should use current time when check_time is None."""
        # Just verify it doesn't crash
        result = is_market_hours_for_ticker("SPX")
        assert isinstance(result, bool)
