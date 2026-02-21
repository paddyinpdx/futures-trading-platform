"""
Unit tests for backtest concurrency guard and cancellation propagation.

Tests the process pool dispatch, worker capacity limits, and cancellation
logic in backtest_service.py. These test control flow, not trading logic,
so mocking the heavy dependencies (db_pool, trading_engine) is appropriate.
"""

from unittest.mock import AsyncMock, patch

import pytest

from services.backtesting.backtest_service import (
    MAX_BACKTEST_WORKERS,
    _cancelled_runs,
    cancel_backtest,
    clear_cancelled,
    run_backtest,
)


@pytest.fixture(autouse=True)
async def clean_state():
    """Ensure active count and cancelled set are clean between tests."""
    import services.backtesting.backtest_service as svc

    original_count = svc._active_backtest_count
    yield
    svc._active_backtest_count = original_count
    _cancelled_runs.clear()


class TestBacktestConcurrencyGuard:
    """Tests that concurrent backtests are limited to MAX_BACKTEST_WORKERS."""

    @pytest.mark.asyncio
    async def test_rejects_when_all_workers_busy(self):
        """When MAX_BACKTEST_WORKERS are active, run_backtest returns an error."""
        import services.backtesting.backtest_service as svc

        svc._active_backtest_count = MAX_BACKTEST_WORKERS

        mock_config = AsyncMock()
        mock_config.backtest_run_id = None

        result = await run_backtest(
            run_config=mock_config,
            db_pool=AsyncMock(),
            trading_engine=AsyncMock(),
            config={},
        )

        assert "error" in result
        assert "workers are busy" in str(result["error"])

    @pytest.mark.asyncio
    async def test_allows_backtest_when_workers_available(self):
        """When workers are available, backtest should proceed."""
        import services.backtesting.backtest_service as svc

        svc._active_backtest_count = 0

        with patch("services.backtesting.backtest_service.asyncio.get_running_loop") as mock_loop:
            # Make run_in_executor return the mock result directly
            mock_loop.return_value.run_in_executor = AsyncMock(
                return_value='{"status": "completed"}'
            )

            mock_config = AsyncMock()
            mock_config.model_dump_json.return_value = '{"test": true}'

            result = await run_backtest(
                run_config=mock_config,
                db_pool=AsyncMock(),
                trading_engine=AsyncMock(),
                config={},
            )

            assert result["status"] == "completed"

        # Count should be decremented after completion
        assert svc._active_backtest_count == 0

    @pytest.mark.asyncio
    async def test_count_decremented_on_worker_exception(self):
        """Active count must be decremented even if worker raises."""
        import services.backtesting.backtest_service as svc

        svc._active_backtest_count = 0

        with patch("services.backtesting.backtest_service.asyncio.get_running_loop") as mock_loop:
            mock_loop.return_value.run_in_executor = AsyncMock(
                side_effect=RuntimeError("worker crashed")
            )

            mock_config = AsyncMock()
            mock_config.model_dump_json.return_value = '{"test": true}'

            result = await run_backtest(
                run_config=mock_config,
                db_pool=AsyncMock(),
                trading_engine=AsyncMock(),
                config={},
            )

            # Should return error dict, not raise
            assert "error" in result
            assert "worker crashed" in str(result["error"])

        # Count must be decremented despite exception
        assert svc._active_backtest_count == 0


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
            from services.backtesting.backtest_service import _run_backtest_impl

            run_config = BacktestRunConfig(
                date_start=date(2026, 2, 10),
                date_end=date(2026, 2, 12),
                profile_name="TEST",
                position=PositionConfig(ticker="MES", quantity=1),
                qualification={},
                skip_qualification=False,
                config_settings=None,
            )

            await _run_backtest_impl(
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
            # Mock DB cancellation check to return False (test in-process path)
            with patch(
                "services.backtesting.backtest_service._check_cancelled_in_db",
                new_callable=AsyncMock,
                return_value=False,
            ):
                from services.backtesting.backtest_service import _run_backtest_impl

                run_config = BacktestRunConfig(
                    date_start=date(2026, 2, 10),
                    date_end=date(2026, 2, 12),
                    profile_name="TEST",
                    position=PositionConfig(ticker="MES", quantity=1),
                    qualification={},
                    skip_qualification=False,
                    config_settings=None,
                    backtest_run_id=run_uuid,
                )

                await _run_backtest_impl(
                    run_config=run_config,
                    db_pool=AsyncMock(),
                    trading_engine=AsyncMock(),
                    config={},
                )

                # Day 1 completes, but cancellation is detected before day 2 starts
                assert mock_single_day.call_count == 1

        # Cleanup
        clear_cancelled(run_id_str)

    @pytest.mark.asyncio
    async def test_db_cancellation_check_between_days(self):
        """When DB status is 'cancelled', loop should break (cross-process)."""
        from datetime import date
        from uuid import uuid4

        from schemas.backtest import BacktestRunConfig, PositionConfig

        run_uuid = uuid4()

        with patch(
            "services.backtesting.backtest_service._run_single_day_impl",
            new_callable=AsyncMock,
            return_value={"status": "completed", "date": "2026-02-10", "trade_pnl": 50.0},
        ) as mock_single_day:
            # DB check runs BEFORE each day. 3-day range needs 3 checks:
            # Before day 1: False (proceed), Before day 2: False (proceed),
            # Before day 3: True (cancel)
            with patch(
                "services.backtesting.backtest_service._check_cancelled_in_db",
                new_callable=AsyncMock,
                side_effect=[False, False, True],
            ):
                from services.backtesting.backtest_service import _run_backtest_impl

                run_config = BacktestRunConfig(
                    date_start=date(2026, 2, 10),
                    date_end=date(2026, 2, 12),
                    profile_name="TEST",
                    position=PositionConfig(ticker="MES", quantity=1),
                    qualification={},
                    skip_qualification=False,
                    config_settings=None,
                    backtest_run_id=run_uuid,
                )

                await _run_backtest_impl(
                    run_config=run_config,
                    db_pool=AsyncMock(),
                    trading_engine=AsyncMock(),
                    config={},
                )

                # Day 1 and day 2 complete, but DB cancellation before day 3
                assert mock_single_day.call_count == 2
