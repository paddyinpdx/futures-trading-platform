"""
Unit tests for TimeContext.

Tests the context's role as the SINGLE SOURCE OF TRUTH for timestamps
during backtesting and simulation.
"""

from datetime import datetime

import pytest
import pytz

# Skip if pydantic not installed (required by core modules via schemas)
pydantic = pytest.importorskip("pydantic", reason="pydantic required for historical_context tests")

from constants.market import PT_TZ
from context import TimeContext


class TestTimeContext:
    """Tests for TimeContext."""

    def test_create_empty_context(self):
        """Context can be created with just ticker (minimal)."""
        context = TimeContext(ticker="SPX")
        assert context.current_time is None
        assert context.prices == []
        assert context.levels == []
        assert context.zones == []
        assert context.ticker == "SPX"

    def test_create_context_with_current_time(self):
        """Context can be created with ticker and current_time (for simulation)."""
        now = datetime.now(pytz.UTC)
        context = TimeContext(ticker="SPX", current_time=now)
        assert context.current_time == now

    def test_current_time_is_mutable(self):
        """current_time can be updated as simulation progresses."""
        tz = PT_TZ
        t1 = tz.localize(datetime(2026, 1, 5, 7, 0, 0))
        t2 = tz.localize(datetime(2026, 1, 5, 7, 30, 0))

        context = TimeContext(ticker="SPX", current_time=t1)
        assert context.current_time == t1

        context.current_time = t2
        assert context.current_time == t2

    def test_ticker_is_required(self):
        """Context raises TypeError if ticker not provided (enforced by type system)."""
        import pytest

        with pytest.raises(TypeError, match="missing 1 required keyword-only argument: 'ticker'"):
            TimeContext()


class TestTimeContextPrices:
    """Tests for price lookups."""

    @pytest.fixture
    def context_with_prices(self):
        """Create context with test price data."""
        tz = PT_TZ
        prices = [
            (tz.localize(datetime(2026, 1, 5, 6, 30, 0)), 6900.0),
            (tz.localize(datetime(2026, 1, 5, 7, 0, 0)), 6905.0),
            (tz.localize(datetime(2026, 1, 5, 7, 30, 0)), 6910.0),
            (tz.localize(datetime(2026, 1, 5, 8, 0, 0)), 6915.0),
        ]
        return TimeContext(prices=prices, ticker="SPX")

    def test_get_price_no_current_time(self, context_with_prices):
        """Returns None when current_time not set."""
        assert context_with_prices.get_price("SPX") is None

    def test_get_price_before_first_data(self, context_with_prices):
        """Returns None when current_time is before first price."""
        tz = PT_TZ
        context_with_prices.current_time = tz.localize(datetime(2026, 1, 5, 6, 0, 0))
        assert context_with_prices.get_price("SPX") is None

    def test_get_price_exact_match(self, context_with_prices):
        """Returns price at exact timestamp."""
        tz = PT_TZ
        context_with_prices.current_time = tz.localize(datetime(2026, 1, 5, 7, 0, 0))
        assert context_with_prices.get_price("SPX") == 6905.0

    def test_get_price_between_timestamps(self, context_with_prices):
        """Returns most recent price before current_time."""
        tz = PT_TZ
        context_with_prices.current_time = tz.localize(datetime(2026, 1, 5, 7, 15, 0))
        assert context_with_prices.get_price("SPX") == 6905.0

    def test_get_price_after_last_data(self, context_with_prices):
        """Returns last price when current_time is after all data."""
        tz = PT_TZ
        context_with_prices.current_time = tz.localize(datetime(2026, 1, 5, 9, 0, 0))
        assert context_with_prices.get_price("SPX") == 6915.0

    def test_get_price_wrong_ticker(self, context_with_prices):
        """Returns None for wrong ticker."""
        tz = PT_TZ
        context_with_prices.current_time = tz.localize(datetime(2026, 1, 5, 7, 30, 0))
        assert context_with_prices.get_price("SPY") is None

    def test_get_price_at_specific_time(self, context_with_prices):
        """get_price_at() returns price at specific timestamp."""
        tz = PT_TZ
        ts = tz.localize(datetime(2026, 1, 5, 7, 30, 0))
        assert context_with_prices.get_price_at(ts, "SPX") == 6910.0


class TestTimeContextLevels:
    """Tests for level lookups."""

    @pytest.fixture
    def context_with_levels(self):
        """Create context with test level data."""
        tz = PT_TZ
        levels = [
            {
                "name": "5m8EMA",
                "price": 6900.0,
                "timestamp": tz.localize(datetime(2026, 1, 5, 6, 30, 0)),
                "display_name": "5m 8 EMA",
            },
            {
                "name": "5m8EMA",
                "price": 6905.0,
                "timestamp": tz.localize(datetime(2026, 1, 5, 7, 0, 0)),
                "display_name": "5m 8 EMA",
            },
            {
                "name": "5m21EMA",
                "price": 6890.0,
                "timestamp": tz.localize(datetime(2026, 1, 5, 6, 30, 0)),
                "display_name": "5m 21 EMA",
            },
        ]
        return TimeContext(levels=levels, ticker="SPX")

    def test_get_level_no_current_time(self, context_with_levels):
        """Returns None when current_time not set."""
        assert context_with_levels.get_level("SPX", "5m8EMA") is None

    def test_get_level_returns_most_recent(self, context_with_levels):
        """Returns most recent level value at or before current_time."""
        tz = PT_TZ
        context_with_levels.current_time = tz.localize(datetime(2026, 1, 5, 7, 30, 0))
        assert context_with_levels.get_level("SPX", "5m8EMA") == 6905.0

    def test_get_level_wrong_ticker(self, context_with_levels):
        """Returns None for wrong ticker."""
        tz = PT_TZ
        context_with_levels.current_time = tz.localize(datetime(2026, 1, 5, 7, 30, 0))
        assert context_with_levels.get_level("SPY", "5m8EMA") is None

    def test_get_levels_dict(self, context_with_levels):
        """get_levels() returns dict of all levels at current_time with metadata."""
        tz = PT_TZ
        context_with_levels.current_time = tz.localize(datetime(2026, 1, 5, 7, 30, 0))
        levels = context_with_levels.get_levels("SPX")
        # New format returns dict with price, display_name, created_at, ticker
        assert levels["5m8EMA"]["price"] == 6905.0
        assert levels["5m8EMA"]["ticker"] == "SPX"
        assert levels["5m21EMA"]["price"] == 6890.0


class TestTimeContextZones:
    """Tests for FVG zone lookups."""

    @pytest.fixture
    def context_with_zones(self):
        """Create context with test zone data."""
        tz = PT_TZ
        zones = [
            {
                "id": 1,
                "direction": "demand",
                "top": 6910.0,
                "bottom": 6900.0,
                "created_at": tz.localize(datetime(2026, 1, 5, 6, 30, 0)),
                "invalidated_at": None,
            },
            {
                "id": 2,
                "direction": "supply",
                "top": 6950.0,
                "bottom": 6940.0,
                "created_at": tz.localize(datetime(2026, 1, 5, 7, 0, 0)),
                "invalidated_at": tz.localize(datetime(2026, 1, 5, 8, 0, 0)),
            },
        ]
        return TimeContext(zones=zones, ticker="SPX")

    def test_get_active_zones_no_current_time(self, context_with_zones):
        """Returns empty list when current_time not set."""
        assert context_with_zones.get_active_zones("SPX") == []

    def test_get_active_zones_before_creation(self, context_with_zones):
        """Returns empty list when before zone creation."""
        tz = PT_TZ
        context_with_zones.current_time = tz.localize(datetime(2026, 1, 5, 6, 0, 0))
        assert context_with_zones.get_active_zones("SPX") == []

    def test_get_active_zones_after_creation(self, context_with_zones):
        """Returns active zones after creation."""
        tz = PT_TZ
        context_with_zones.current_time = tz.localize(datetime(2026, 1, 5, 7, 30, 0))
        zones = context_with_zones.get_active_zones("SPX")
        assert len(zones) == 2
        assert zones[0]["direction"] == "demand"
        assert zones[1]["direction"] == "supply"

    def test_get_active_zones_respects_invalidation(self, context_with_zones):
        """Doesn't return zones that have been invalidated."""
        tz = PT_TZ
        context_with_zones.current_time = tz.localize(datetime(2026, 1, 5, 8, 30, 0))
        zones = context_with_zones.get_active_zones("SPX")
        assert len(zones) == 1
        assert zones[0]["direction"] == "demand"

    def test_get_active_zones_excludes_by_id(self):
        """Zones with IDs in excluded_ids set should be filtered out."""
        tz = PT_TZ
        zones = [
            {
                "id": 101,
                "direction": "demand",
                "top": 6910.0,
                "bottom": 6900.0,
                "created_at": tz.localize(datetime(2026, 1, 5, 6, 30, 0)),
                "invalidated_at": None,
            },
            {
                "id": 102,
                "direction": "supply",
                "top": 6950.0,
                "bottom": 6940.0,
                "created_at": tz.localize(datetime(2026, 1, 5, 7, 0, 0)),
                "invalidated_at": None,
            },
        ]
        context = TimeContext(zones=zones, ticker="SPX")
        context.current_time = tz.localize(datetime(2026, 1, 5, 7, 30, 0))

        # Without exclusion: both zones returned
        all_zones = context.get_active_zones("SPX")
        assert len(all_zones) == 2

        # With exclusion: zone 101 filtered out
        filtered = context.get_active_zones("SPX", excluded_ids={101})
        assert len(filtered) == 1
        assert filtered[0]["direction"] == "supply"


class TestTimeContextUsagePattern:
    """Tests for typical usage patterns in backtesting."""

    def test_update_current_time_during_backtest(self):
        """Demonstrates updating current_time as backtest progresses."""
        tz = PT_TZ
        prices = [
            (tz.localize(datetime(2026, 1, 5, 7, 0, 0)), 6900.0),
            (tz.localize(datetime(2026, 1, 5, 7, 30, 0)), 6910.0),
            (tz.localize(datetime(2026, 1, 5, 8, 0, 0)), 6920.0),
        ]
        context = TimeContext(prices=prices, ticker="SPX")

        # Simulate backtest loop
        for ts, expected_price in prices:
            context.current_time = ts
            assert context.get_price("SPX") == expected_price

    def test_context_as_authority_for_db_timestamps(self):
        """Context.current_time should be used for DB writes."""
        tz = PT_TZ
        signal_time = tz.localize(datetime(2026, 1, 5, 7, 30, 0))

        context = TimeContext(ticker="SPX", current_time=signal_time)

        # In actual code, this would be:
        # await trade_repo.create_trade({
        #     ...,
        #     "opened_at": context.current_time,
        # })
        assert context.current_time == signal_time

    def test_minimal_context_for_simulation(self):
        """Simulation can use minimal context with ticker and current_time."""
        now = datetime.now(pytz.UTC)
        context = TimeContext(ticker="SPX", current_time=now)

        # Services should be able to use context even without pre-loaded data
        assert context.current_time == now
        assert context.get_price("SPX") is None  # No data, but doesn't crash
        assert context.get_levels("SPX") == {}  # No data, returns empty dict


class TestTimeContextCandles5m:
    """Tests for pre-built 5-min OHLC candles."""

    @pytest.fixture
    def context_with_ticks(self):
        """Create context with tick data spanning multiple 5-min bars."""
        tz = PT_TZ
        # Ticks across three 5-min bars: 07:00-07:05, 07:05-07:10, 07:10-07:15
        prices = [
            (tz.localize(datetime(2026, 1, 5, 7, 0, 0)), 100.0),
            (tz.localize(datetime(2026, 1, 5, 7, 1, 0)), 102.0),  # high of bar 1
            (tz.localize(datetime(2026, 1, 5, 7, 3, 0)), 99.0),  # low of bar 1
            (tz.localize(datetime(2026, 1, 5, 7, 4, 0)), 101.0),  # close of bar 1
            (tz.localize(datetime(2026, 1, 5, 7, 5, 0)), 101.5),
            (tz.localize(datetime(2026, 1, 5, 7, 7, 0)), 103.0),
            (tz.localize(datetime(2026, 1, 5, 7, 9, 0)), 102.5),  # close of bar 2
            (tz.localize(datetime(2026, 1, 5, 7, 10, 0)), 104.0),
            (tz.localize(datetime(2026, 1, 5, 7, 14, 0)), 105.0),  # close of bar 3
        ]
        return TimeContext(prices=prices, ticker="MES")

    def test_candles_built_at_construction(self, context_with_ticks):
        """5-min candles are pre-built in __post_init__."""
        assert len(context_with_ticks._candles_5m) == 3

    def test_candle_ohlc_values(self, context_with_ticks):
        """Candles have correct OHLC values."""
        bar1 = context_with_ticks._candles_5m[0]
        # bar_close_time, open, high, low, close
        assert bar1[1] == 100.0  # open
        assert bar1[2] == 102.0  # high
        assert bar1[3] == 99.0  # low
        assert bar1[4] == 101.0  # close

    def test_get_candles_5m_slices_to_current_time(self, context_with_ticks):
        """get_candles_5m returns only candles up to current_time."""
        tz = PT_TZ
        # Set time between bar 2 and bar 3 close
        context_with_ticks.current_time = tz.localize(datetime(2026, 1, 5, 7, 11, 0))
        candles = context_with_ticks.get_candles_5m()
        # Bar 1 closes at 07:05, bar 2 closes at 07:10 — both before 07:11
        # Bar 3 closes at 07:15 — after 07:11, excluded
        assert len(candles) == 2

    def test_get_candles_5m_wrong_ticker(self, context_with_ticks):
        """Returns empty list for wrong ticker."""
        context_with_ticks.current_time = datetime.now(pytz.UTC)
        assert context_with_ticks.get_candles_5m("SPX") == []

    def test_get_candles_5m_no_current_time(self, context_with_ticks):
        """Returns all candles when current_time is not set."""
        candles = context_with_ticks.get_candles_5m()
        assert len(candles) == 3

    def test_empty_context_has_no_candles(self):
        """Context with no prices has no pre-built candles."""
        context = TimeContext(ticker="MES")
        assert context._candles_5m == []
        assert context.get_candles_5m() == []

    def test_warmup_prices_included(self):
        """Candles are built from warmup_prices + day prices combined."""
        tz = PT_TZ
        warmup = [
            (tz.localize(datetime(2026, 1, 4, 7, 0, 0)), 90.0),
            (tz.localize(datetime(2026, 1, 4, 7, 4, 0)), 91.0),
        ]
        day = [
            (tz.localize(datetime(2026, 1, 5, 7, 0, 0)), 100.0),
            (tz.localize(datetime(2026, 1, 5, 7, 4, 0)), 101.0),
        ]
        context = TimeContext(ticker="MES", prices=day, warmup_prices=warmup)
        # 1 candle from warmup + 1 from day
        assert len(context._candles_5m) == 2
