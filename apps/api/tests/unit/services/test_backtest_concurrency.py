"""
Unit tests for backtest concurrency guard and cancellation propagation.

Tests the lock-based concurrency guard and multi-day loop cancellation logic
in backtest_service.py. These test control flow, not trading logic, so mocking
the heavy dependencies (db_pool, trading_engine) is appropriate.
"""

from unittest.mock import AsyncMock, patch

import pytest

from services.backtesting.backtest_service import (
    _backtest_lock,
    _cancelled_runs,
    cancel_backtest,
    clear_cancelled,
    run_backtest,
)


@pytest.fixture(autouse=True)
async def clean_lock():
    """Ensure lock is released and cancelled set is clean between tests."""
    yield
    # Force-release if a test left it locked
    if _backtest_lock.locked():
        _backtest_lock.release()
    _cancelled_runs.clear()


class TestBacktestConcurrencyGuard:
    """Tests that only one backtest can run at a time."""

    @pytest.mark.asyncio
    async def test_rejects_concurrent_backtest(self):
        """When lock is held, run_backtest returns an error immediately."""
        # Acquire the lock to simulate a running backtest
        await _backtest_lock.acquire()

        try:
            mock_config = AsyncMock()
            mock_config.backtest_run_id = None

            result = await run_backtest(
                run_config=mock_config,
                db_pool=AsyncMock(),
                trading_engine=AsyncMock(),
                config={},
            )

            assert "error" in result
            assert "already running" in str(result["error"])
        finally:
            _backtest_lock.release()

    @pytest.mark.asyncio
    async def test_allows_backtest_after_previous_completes(self):
        """After a backtest finishes (lock released), a new one should proceed."""
        # Verify lock is free
        assert not _backtest_lock.locked()

        # Mock _run_backtest_impl to return immediately
        with patch(
            "services.backtesting.backtest_service._run_backtest_impl",
            new_callable=AsyncMock,
            return_value={"status": "completed"},
        ) as mock_impl:
            mock_config = AsyncMock()
            result = await run_backtest(
                run_config=mock_config,
                db_pool=AsyncMock(),
                trading_engine=AsyncMock(),
                config={},
            )

            assert result["status"] == "completed"
            mock_impl.assert_called_once()

        # Lock should be released after completion
        assert not _backtest_lock.locked()

    @pytest.mark.asyncio
    async def test_lock_released_on_exception(self):
        """Lock must be released even if _run_backtest_impl raises."""
        with patch(
            "services.backtesting.backtest_service._run_backtest_impl",
            new_callable=AsyncMock,
            side_effect=RuntimeError("boom"),
        ):
            mock_config = AsyncMock()
            with pytest.raises(RuntimeError, match="boom"):
                await run_backtest(
                    run_config=mock_config,
                    db_pool=AsyncMock(),
                    trading_engine=AsyncMock(),
                    config={},
                )

        # Lock must be released despite exception
        assert not _backtest_lock.locked()


class TestCancellationPropagation:
    """Tests that cancellation stops the multi-day loop."""

    @pytest.mark.asyncio
    async def test_cancelled_day_stops_loop(self):
        """When _run_single_day_impl returns cancelled, remaining days should be skipped."""
        from datetime import date

        from schemas.backtest import BacktestRunConfig, PositionConfig

        # 3-day range: day 1 completes, day 2 cancelled, day 3 should be skipped
        day_results = [
            {"status": "completed", "date": "2026-02-10", "trade_pnl": 100.0},
            {"status": "cancelled", "date": "2026-02-11"},
            # Day 3 should never be called
        ]

        with patch(
            "services.backtesting.backtest_service._run_single_day_impl",
            new_callable=AsyncMock,
            side_effect=day_results,
        ) as mock_single_day:
            run_config = BacktestRunConfig(
                date_start=date(2026, 2, 10),
                date_end=date(2026, 2, 12),
                profile_name="TEST",
                position=PositionConfig(ticker="MES1", quantity=1),
                qualification={},
                skip_qualification=False,
                config_settings=None,
            )

            await run_backtest(
                run_config=run_config,
                db_pool=AsyncMock(),
                trading_engine=AsyncMock(),
                config={},
            )

            # Should have been called for day 1 and day 2, but NOT day 3
            assert mock_single_day.call_count == 2

    @pytest.mark.asyncio
    async def test_cancellation_between_days_stops_loop(self):
        """When is_cancelled() returns True between days, loop should break."""
        from datetime import date
        from uuid import uuid4

        from schemas.backtest import BacktestRunConfig, PositionConfig

        run_uuid = uuid4()
        run_id_str = str(run_uuid)

        async def day1_then_cancel(*args, **kwargs):
            """First day completes, then mark cancelled before day 2."""
            cancel_backtest(run_id_str)
            return {"status": "completed", "date": "2026-02-10", "trade_pnl": 50.0}

        with patch(
            "services.backtesting.backtest_service._run_single_day_impl",
            new_callable=AsyncMock,
            side_effect=day1_then_cancel,
        ) as mock_single_day:
            run_config = BacktestRunConfig(
                date_start=date(2026, 2, 10),
                date_end=date(2026, 2, 12),
                profile_name="TEST",
                position=PositionConfig(ticker="MES1", quantity=1),
                qualification={},
                skip_qualification=False,
                config_settings=None,
                backtest_run_id=run_uuid,
            )

            await run_backtest(
                run_config=run_config,
                db_pool=AsyncMock(),
                trading_engine=AsyncMock(),
                config={},
            )

            # Day 1 completes, but cancellation is detected before day 2 starts
            assert mock_single_day.call_count == 1

        # Cleanup
        clear_cancelled(run_id_str)
