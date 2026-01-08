"""
Unit tests for positions update scheduler.

Tests that the scheduler correctly passes all required parameters
to _get_option_quote for live quote fetching.

These tests require Docker dependencies. Run via:
    docker exec keryx-api python -m pytest tests/unit/schedulers/ -v

Or run API tests which test the full integration:
    pytest tests/api/test_positions.py -v
"""

from datetime import datetime
from decimal import Decimal
import importlib.util
import os
import sys
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytz

from options.types import OptionQuote


# Check if we can import the scheduler (requires Docker dependencies)
@pytest.fixture(scope="module")
def positions_module():
    """Load positions scheduler module, skip if dependencies unavailable."""
    try:
        # Try direct file loading to avoid __init__.py import chain
        module_path = os.path.join(
            os.path.dirname(__file__), "..", "..", "..", "schedulers", "positions.py"
        )
        module_path = os.path.abspath(module_path)

        spec = importlib.util.spec_from_file_location("positions_scheduler", module_path)
        module = importlib.util.module_from_spec(spec)

        # Add parent path for imports within the module
        sys.path.insert(0, os.path.dirname(os.path.dirname(module_path)))

        spec.loader.exec_module(module)
        return module
    except ModuleNotFoundError as e:
        pytest.skip(f"Scheduler dependencies not available locally: {e}")


class TestPositionsUpdateScheduler:
    """Tests for positions_update_scheduler function."""

    @pytest.fixture
    def mock_trading_engine(self):
        """Mock trading engine with required methods."""
        engine = MagicMock()
        engine.is_market_hours = MagicMock(return_value=True)
        engine._current_time = MagicMock(
            return_value=datetime.now(pytz.timezone("America/Los_Angeles")).time()
        )
        engine.get_open_trades = AsyncMock(return_value=[])
        engine._get_option_quote = AsyncMock()
        return engine

    @pytest.fixture
    def mock_schwab_client(self):
        """Mock Schwab client."""
        client = MagicMock()
        client.get_underlying_price = MagicMock(return_value=6920.0)
        return client

    @pytest.fixture
    def mock_db_pool(self):
        """Mock database pool."""
        pool = MagicMock()
        pool.fetch = AsyncMock(return_value=[])
        return pool

    @pytest.fixture
    def sample_open_trade(self):
        """Sample open trade with option_symbol."""
        return {
            "id": "test-trade-id",
            "ticker": "SPX",
            "option_type": "call",
            "strike": Decimal("6920.00"),
            "entry_option_price": Decimal("10.00"),
            "option_symbol": "SPXW  260108C06920000",
            "breakeven_triggered": False,
            "trading_account": "Brokerage",
        }

    @pytest.fixture
    def sample_option_quote(self):
        """Sample option quote returned by _get_option_quote."""
        return OptionQuote(
            option_type="call",
            strike=Decimal("6920"),
            underlying_price=Decimal("6925"),
            price=Decimal("12.00"),
            intrinsic=Decimal("5.00"),
            extrinsic=Decimal("7.00"),
            delta=Decimal("0.55"),
            minutes_to_expiry=120,
            source="schwab",
        )

    @pytest.mark.asyncio
    async def test_get_option_quote_called_with_option_symbol_and_schwab_client(
        self,
        positions_module,
        mock_trading_engine,
        mock_schwab_client,
        mock_db_pool,
        sample_open_trade,
        sample_option_quote,
    ):
        """
        Verify _get_option_quote is called with option_symbol and schwab_client.

        This test exists because a bug was introduced where the scheduler
        called _get_option_quote without these parameters, causing live
        quote fetching to fail with:
        "No price data available for CALL 6920.00. Provide either
        simulation_timestamp (for historical) or schwab_client + option_symbol (for live)."
        """
        # Setup
        mock_trading_engine.get_open_trades = AsyncMock(return_value=[sample_open_trade])
        mock_trading_engine._get_option_quote = AsyncMock(return_value=sample_option_quote)

        positions_update_scheduler = positions_module.positions_update_scheduler

        # Create wrapper functions that return our mocks
        def get_engine():
            return mock_trading_engine

        def get_schwab():
            return mock_schwab_client

        def get_db():
            return mock_db_pool

        # Patch datetime to be on a quarter hour during market hours
        mock_now = datetime(2026, 1, 8, 10, 0, 0, tzinfo=pytz.timezone("America/Los_Angeles"))

        # Patch directly on the loaded module
        original_datetime = positions_module.datetime
        original_sleep = positions_module.asyncio.sleep
        original_notify = positions_module.notify

        call_count = 0

        async def controlled_sleep(seconds):
            nonlocal call_count
            call_count += 1
            if call_count > 2:
                raise RuntimeError("Exit scheduler loop")

        try:
            # Apply patches
            mock_dt = MagicMock()
            mock_dt.now.return_value = mock_now
            positions_module.datetime = mock_dt
            positions_module.asyncio.sleep = controlled_sleep
            positions_module.notify = MagicMock()

            try:
                await positions_update_scheduler(get_engine, get_schwab, get_db)
            except RuntimeError:
                pass  # Expected - we use this to exit the infinite loop
        finally:
            # Restore original functions
            positions_module.datetime = original_datetime
            positions_module.asyncio.sleep = original_sleep
            positions_module.notify = original_notify

        # Verify _get_option_quote was called
        assert (
            mock_trading_engine._get_option_quote.called
        ), "_get_option_quote should be called when there are open trades"

        # Get the call arguments
        call_kwargs = mock_trading_engine._get_option_quote.call_args

        # Verify option_symbol was passed
        assert (
            "option_symbol" in call_kwargs.kwargs
        ), "_get_option_quote must be called with option_symbol parameter"
        assert (
            call_kwargs.kwargs["option_symbol"] == "SPXW  260108C06920000"
        ), "option_symbol should match the trade's option_symbol"

        # Verify schwab_client was passed
        assert (
            "schwab_client" in call_kwargs.kwargs
        ), "_get_option_quote must be called with schwab_client parameter"
        assert (
            call_kwargs.kwargs["schwab_client"] is mock_schwab_client
        ), "schwab_client should be the client from get_schwab_client()"

    @pytest.mark.asyncio
    async def test_scheduler_handles_quote_error_gracefully(
        self,
        positions_module,
        mock_trading_engine,
        mock_schwab_client,
        mock_db_pool,
        sample_open_trade,
    ):
        """
        Verify scheduler catches and logs errors without crashing.
        """
        # Setup - make _get_option_quote raise an error
        mock_trading_engine.get_open_trades = AsyncMock(return_value=[sample_open_trade])
        mock_trading_engine._get_option_quote = AsyncMock(
            side_effect=ValueError("No price data available")
        )

        positions_update_scheduler = positions_module.positions_update_scheduler

        def get_engine():
            return mock_trading_engine

        def get_schwab():
            return mock_schwab_client

        def get_db():
            return mock_db_pool

        mock_now = datetime(2026, 1, 8, 10, 0, 0, tzinfo=pytz.timezone("America/Los_Angeles"))

        # Store originals
        original_datetime = positions_module.datetime
        original_sleep = positions_module.asyncio.sleep
        original_notify = positions_module.notify
        original_log_error = positions_module.log_error

        call_count = 0
        error_logged = False

        async def controlled_sleep(seconds):
            nonlocal call_count
            call_count += 1
            if call_count > 2:
                raise RuntimeError("Exit scheduler loop")

        def mock_log_error(msg):
            nonlocal error_logged
            error_logged = True

        try:
            mock_dt = MagicMock()
            mock_dt.now.return_value = mock_now
            positions_module.datetime = mock_dt
            positions_module.asyncio.sleep = controlled_sleep
            positions_module.notify = MagicMock()
            positions_module.log_error = mock_log_error

            try:
                await positions_update_scheduler(get_engine, get_schwab, get_db)
            except RuntimeError:
                pass
        finally:
            positions_module.datetime = original_datetime
            positions_module.asyncio.sleep = original_sleep
            positions_module.notify = original_notify
            positions_module.log_error = original_log_error

        # Verify error was logged (scheduler should catch exceptions)
        assert error_logged, "Errors should be logged, not crash the scheduler"

    @pytest.mark.asyncio
    async def test_scheduler_skips_outside_market_hours(
        self,
        positions_module,
        mock_trading_engine,
        mock_schwab_client,
        mock_db_pool,
    ):
        """Verify scheduler skips processing outside market hours."""
        mock_trading_engine.is_market_hours = MagicMock(return_value=False)

        positions_update_scheduler = positions_module.positions_update_scheduler

        def get_engine():
            return mock_trading_engine

        def get_schwab():
            return mock_schwab_client

        def get_db():
            return mock_db_pool

        mock_now = datetime(2026, 1, 8, 10, 0, 0, tzinfo=pytz.timezone("America/Los_Angeles"))

        # Store originals
        original_datetime = positions_module.datetime
        original_sleep = positions_module.asyncio.sleep

        call_count = 0

        async def controlled_sleep(seconds):
            nonlocal call_count
            call_count += 1
            if call_count > 2:
                raise RuntimeError("Exit scheduler loop")

        try:
            mock_dt = MagicMock()
            mock_dt.now.return_value = mock_now
            positions_module.datetime = mock_dt
            positions_module.asyncio.sleep = controlled_sleep

            try:
                await positions_update_scheduler(get_engine, get_schwab, get_db)
            except RuntimeError:
                pass
        finally:
            positions_module.datetime = original_datetime
            positions_module.asyncio.sleep = original_sleep

        # get_open_trades should not be called outside market hours
        assert (
            not mock_trading_engine.get_open_trades.called
        ), "Should not fetch trades outside market hours"
