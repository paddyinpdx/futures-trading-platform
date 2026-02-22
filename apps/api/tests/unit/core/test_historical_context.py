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
                "direction": "demand",
                "top": 6910.0,
                "bottom": 6900.0,
                "created_at": tz.localize(datetime(2026, 1, 5, 6, 30, 0)),
                "invalidated_at": None,
            },
            {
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


class TestTimeContextComputedVWAP:
    """Tests for computed VWAP lookups (daily, daily-alt, weekly, 2-day)."""

    @pytest.fixture
    def context_with_weekly_data(self):
        """Create context with price+volume data spanning a week boundary (Sunday 15:00 PST reset).

        Data covers Mon 2026-01-19 through Tue 2026-01-27, crossing a Sunday reset on 2026-01-25.
        Warmup prices provide the previous week's data before the Sunday reset.
        """
        tz = PT_TZ

        # Warmup: previous week (Fri Jan 23 session)
        warmup_prices = [
            (tz.localize(datetime(2026, 1, 23, 7, 0, 0)), 6000.0),
            (tz.localize(datetime(2026, 1, 23, 8, 0, 0)), 6010.0),
            (tz.localize(datetime(2026, 1, 23, 9, 0, 0)), 6020.0),
        ]
        warmup_volumes = [100, 100, 100]

        # Main prices: Mon Jan 26 session (after Sunday Jan 25 15:00 PST reset)
        prices = [
            (tz.localize(datetime(2026, 1, 26, 7, 0, 0)), 6100.0),
            (tz.localize(datetime(2026, 1, 26, 8, 0, 0)), 6110.0),
            (tz.localize(datetime(2026, 1, 26, 9, 0, 0)), 6120.0),
        ]
        volumes = [200, 200, 200]

        return TimeContext(
            ticker="MES",
            prices=prices,
            price_volumes=volumes,
            warmup_prices=warmup_prices,
            warmup_price_volumes=warmup_volumes,
        )

    def test_weekly_vwap_returns_value(self, context_with_weekly_data):
        """get_computed_vwap with 'w' anchor returns a VWAP value after Sunday reset."""
        tz = PT_TZ
        ctx = context_with_weekly_data
        ctx.current_time = tz.localize(datetime(2026, 1, 26, 9, 0, 0))

        vwap = ctx.get_computed_vwap("MES", "w")
        assert vwap is not None
        assert isinstance(vwap, float)

    def test_weekly_vwap_resets_on_sunday(self, context_with_weekly_data):
        """After Sunday reset, weekly VWAP only reflects post-reset bars.

        With equal volumes of 200 at prices 6100, 6110, 6120:
        VWAP = (6100*200 + 6110*200 + 6120*200) / (200+200+200) = 6110.0
        """
        tz = PT_TZ
        ctx = context_with_weekly_data
        ctx.current_time = tz.localize(datetime(2026, 1, 26, 9, 0, 0))

        vwap = ctx.get_computed_vwap("MES", "w")
        # VWAP of equal-volume bars at 6100, 6110, 6120 = 6110.0
        assert vwap == pytest.approx(6110.0)

    def test_weekly_vwap_wrong_ticker(self, context_with_weekly_data):
        """Returns None for wrong ticker."""
        tz = PT_TZ
        ctx = context_with_weekly_data
        ctx.current_time = tz.localize(datetime(2026, 1, 26, 9, 0, 0))

        assert ctx.get_computed_vwap("SPX", "w") is None

    def test_weekly_vwap_no_current_time(self, context_with_weekly_data):
        """Returns None when current_time is not set."""
        assert context_with_weekly_data.get_computed_vwap("MES", "w") is None

    def test_weekly_vwap_appears_in_get_levels(self, context_with_weekly_data):
        """get_levels() includes rvw_w when price+volume data is available."""
        tz = PT_TZ
        ctx = context_with_weekly_data
        ctx.current_time = tz.localize(datetime(2026, 1, 26, 9, 0, 0))

        levels = ctx.get_levels("MES")
        assert "rvw_w" in levels
        assert levels["rvw_w"]["price"] == pytest.approx(6110.0)
        assert levels["rvw_w"]["display_name"] == "Weekly VWAP"

    def test_daily_vwap_also_works(self, context_with_weekly_data):
        """get_computed_vwap with 'd' anchor also works (sanity check)."""
        tz = PT_TZ
        ctx = context_with_weekly_data
        ctx.current_time = tz.localize(datetime(2026, 1, 26, 9, 0, 0))

        vwap = ctx.get_computed_vwap("MES", "d")
        assert vwap is not None
        assert isinstance(vwap, float)
