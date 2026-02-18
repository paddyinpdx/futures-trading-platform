"""
Unit tests for Repositories effective-state logic.

Tests the branching logic that determines which trades to show:
1. No backtest -> non-backtest trades
2. Backtest exists -> backtest trades + post-backtest live trades
3. Open trades carry-forward from past backtests
4. Closed trades use closed_at for date filtering
5. Carried-over trades (opened on day, closed on later day)
"""

from datetime import date, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytz


@pytest.fixture
def mock_repos():
    """Create a Repositories instance with mocked sub-repositories."""
    from repositories import Repositories

    repos = Repositories(db=AsyncMock())

    # Mock backtest_runs repository
    mock_backtest_runs = AsyncMock()
    mock_backtest_runs.get_latest_for_date = AsyncMock(return_value=None)
    mock_backtest_runs.get_latest_completed_before = AsyncMock(return_value=None)

    # Mock trades repository
    mock_trades = AsyncMock()
    mock_trades.get_trades_by_run = AsyncMock(return_value=[])
    mock_trades.get_non_backtest_trades = AsyncMock(return_value=[])
    mock_trades.get_non_backtest_trades_after = AsyncMock(return_value=[])

    # Assign mocks — @property checks `if self._x is None`, so non-None mocks
    # are returned directly without needing class-level patches
    repos._backtest_runs = mock_backtest_runs
    repos._trades = mock_trades

    return repos, mock_trades, mock_backtest_runs


class TestGetTradesForDateNoBacktest:
    """When no backtest exists for the date."""

    @pytest.mark.asyncio
    async def test_returns_non_backtest_open_trades(self, mock_repos):
        """Should return live/sim open trades when no backtest exists."""
        repos, mock_trades, mock_backtest_runs = mock_repos
        today = date(2026, 2, 12)
        day_start = datetime(2026, 2, 12, tzinfo=pytz.UTC)

        live_trades = [{"id": uuid4(), "status": "open", "ticker": "MES1"}]
        mock_trades.get_non_backtest_trades.return_value = live_trades

        result = await repos.get_trades_for_date("open", today, day_start)

        assert result == live_trades
        mock_trades.get_non_backtest_trades.assert_called_once_with(
            ["open"],
            day_start,
            day_start + timedelta(days=1),
            date_field="opened_at",
        )

    @pytest.mark.asyncio
    async def test_returns_non_backtest_closed_trades(self, mock_repos):
        """Should return live/sim closed trades with date_field='closed_at'."""
        repos, mock_trades, mock_backtest_runs = mock_repos
        today = date(2026, 2, 12)
        day_start = datetime(2026, 2, 12, tzinfo=pytz.UTC)

        closed_trades = [{"id": uuid4(), "status": "closed"}]
        mock_trades.get_non_backtest_trades.return_value = closed_trades

        result = await repos.get_trades_for_date("closed", today, day_start)

        assert result == closed_trades
        mock_trades.get_non_backtest_trades.assert_called_once_with(
            ["closed"],
            day_start,
            day_start + timedelta(days=1),
            date_field="closed_at",
        )

    @pytest.mark.asyncio
    async def test_returns_non_backtest_pending_trades(self, mock_repos):
        """Should return live/sim pending trades with date_field='opened_at'."""
        repos, mock_trades, mock_backtest_runs = mock_repos
        today = date(2026, 2, 12)
        day_start = datetime(2026, 2, 12, tzinfo=pytz.UTC)

        pending = [{"id": uuid4(), "status": "pending"}]
        mock_trades.get_non_backtest_trades.return_value = pending

        result = await repos.get_trades_for_date("pending", today, day_start)

        assert result == pending
        mock_trades.get_non_backtest_trades.assert_called_once_with(
            ["pending", "cancelled", "expired", "invalidated"],
            day_start,
            day_start + timedelta(days=1),
            date_field="opened_at",
        )


class TestGetTradesForDateWithBacktest:
    """When a backtest exists for the date."""

    @pytest.mark.asyncio
    async def test_returns_backtest_trades_only_when_not_completed(self, mock_repos):
        """Running backtest (no completed_at) should return only backtest trades."""
        repos, mock_trades, mock_backtest_runs = mock_repos
        today = date(2026, 2, 12)
        day_start = datetime(2026, 2, 12, tzinfo=pytz.UTC)

        run_id = uuid4()
        mock_backtest_runs.get_latest_for_date.return_value = {
            "id": run_id,
            "completed_at": None,
        }

        backtest_trades = [{"id": uuid4(), "status": "open", "backtest_run_id": run_id}]
        mock_trades.get_trades_by_run.return_value = backtest_trades

        result = await repos.get_trades_for_date("open", today, day_start)

        assert result == backtest_trades
        mock_trades.get_non_backtest_trades_after.assert_not_called()

    @pytest.mark.asyncio
    async def test_returns_backtest_plus_live_when_completed(self, mock_repos):
        """Completed backtest should return backtest trades + post-backtest live trades."""
        repos, mock_trades, mock_backtest_runs = mock_repos
        today = date(2026, 2, 12)
        day_start = datetime(2026, 2, 12, tzinfo=pytz.UTC)

        run_id = uuid4()
        completed_at = datetime(2026, 2, 12, 10, 0, 0, tzinfo=pytz.UTC)
        mock_backtest_runs.get_latest_for_date.return_value = {
            "id": run_id,
            "completed_at": completed_at,
        }

        bt_trade = {"id": uuid4(), "status": "open", "backtest_run_id": run_id}
        live_trade = {"id": uuid4(), "status": "open", "backtest_run_id": None}
        mock_trades.get_trades_by_run.return_value = [bt_trade]
        mock_trades.get_non_backtest_trades_after.return_value = [live_trade]

        result = await repos.get_trades_for_date("open", today, day_start)

        assert len(result) == 2
        assert result[0] == bt_trade
        assert result[1] == live_trade

    @pytest.mark.asyncio
    async def test_closed_trades_use_closed_at_date_field(self, mock_repos):
        """Closed category should pass date_field='closed_at' to repo methods."""
        repos, mock_trades, mock_backtest_runs = mock_repos
        today = date(2026, 2, 12)
        day_start = datetime(2026, 2, 12, tzinfo=pytz.UTC)
        day_end = day_start + timedelta(days=1)

        run_id = uuid4()
        completed_at = datetime(2026, 2, 12, 10, 0, 0, tzinfo=pytz.UTC)
        mock_backtest_runs.get_latest_for_date.return_value = {
            "id": run_id,
            "completed_at": completed_at,
        }

        await repos.get_trades_for_date("closed", today, day_start)

        mock_trades.get_trades_by_run.assert_called_once_with(
            ["closed"], run_id, day_start, day_end, date_field="closed_at"
        )
        mock_trades.get_non_backtest_trades_after.assert_called_once_with(
            ["closed"], completed_at, day_start, day_end, date_field="closed_at"
        )


class TestGetTradesForDateCarryForward:
    """Open trades carry-forward from past backtests."""

    @pytest.mark.asyncio
    async def test_carry_forward_when_past_backtest_has_open_trades(self, mock_repos):
        """Open trades from a past backtest should appear via carry-forward."""
        repos, mock_trades, mock_backtest_runs = mock_repos
        today = date(2026, 2, 12)
        day_start = datetime(2026, 2, 12, tzinfo=pytz.UTC)

        # No backtest for today
        mock_backtest_runs.get_latest_for_date.return_value = None

        # But a past backtest has open trades
        past_run_id = uuid4()
        past_completed = datetime(2026, 2, 11, 20, 0, 0, tzinfo=pytz.UTC)
        mock_backtest_runs.get_latest_completed_before.return_value = {
            "id": past_run_id,
            "completed_at": past_completed,
        }

        carry_trade = {"id": uuid4(), "status": "open", "backtest_run_id": past_run_id}
        # First call: carry-forward check (no day filter)
        # Second call: actual fetch with day filter
        mock_trades.get_trades_by_run.side_effect = [
            [carry_trade],  # carry-forward check
            [carry_trade],  # actual fetch
        ]
        mock_trades.get_non_backtest_trades_after.return_value = []

        result = await repos.get_trades_for_date("open", today, day_start)

        assert len(result) == 1
        assert result[0]["backtest_run_id"] == past_run_id

    @pytest.mark.asyncio
    async def test_no_carry_forward_when_past_backtest_has_no_open_trades(self, mock_repos):
        """No carry-forward if past backtest has no remaining open trades."""
        repos, mock_trades, mock_backtest_runs = mock_repos
        today = date(2026, 2, 12)
        day_start = datetime(2026, 2, 12, tzinfo=pytz.UTC)

        mock_backtest_runs.get_latest_for_date.return_value = None
        mock_backtest_runs.get_latest_completed_before.return_value = {
            "id": uuid4(),
            "completed_at": datetime(2026, 2, 11, 20, 0, 0, tzinfo=pytz.UTC),
        }

        # Past backtest has no open trades
        mock_trades.get_trades_by_run.return_value = []

        live_trades = [{"id": uuid4(), "status": "open"}]
        mock_trades.get_non_backtest_trades.return_value = live_trades

        result = await repos.get_trades_for_date("open", today, day_start)

        # Falls through to non-backtest path
        assert result == live_trades

    @pytest.mark.asyncio
    async def test_carry_forward_only_for_open_category(self, mock_repos):
        """Carry-forward should NOT happen for closed or pending categories."""
        repos, mock_trades, mock_backtest_runs = mock_repos
        today = date(2026, 2, 12)
        day_start = datetime(2026, 2, 12, tzinfo=pytz.UTC)

        mock_backtest_runs.get_latest_for_date.return_value = None

        # Even though there's a past backtest
        mock_backtest_runs.get_latest_completed_before.return_value = {
            "id": uuid4(),
            "completed_at": datetime(2026, 2, 11, 20, 0, 0, tzinfo=pytz.UTC),
        }

        mock_trades.get_non_backtest_trades.return_value = []

        # For closed trades, carry-forward check should NOT be made
        await repos.get_trades_for_date("closed", today, day_start)

        mock_backtest_runs.get_latest_completed_before.assert_not_called()

    @pytest.mark.asyncio
    async def test_carry_forward_not_checked_for_pending(self, mock_repos):
        """Carry-forward should NOT be checked for pending category."""
        repos, mock_trades, mock_backtest_runs = mock_repos
        today = date(2026, 2, 12)
        day_start = datetime(2026, 2, 12, tzinfo=pytz.UTC)

        mock_backtest_runs.get_latest_for_date.return_value = None
        mock_trades.get_non_backtest_trades.return_value = []

        await repos.get_trades_for_date("pending", today, day_start)

        mock_backtest_runs.get_latest_completed_before.assert_not_called()


class TestGetCarriedOverTradesForDateNoBacktest:
    """When no backtest exists, carried-over should query non-backtest trades."""

    @pytest.mark.asyncio
    async def test_returns_non_backtest_carried_over(self, mock_repos):
        """Should call get_carried_over_trades without backtest_run_id."""
        repos, mock_trades, mock_backtest_runs = mock_repos
        today = date(2026, 2, 12)
        day_start = datetime(2026, 2, 12, tzinfo=pytz.UTC)
        day_end = day_start + timedelta(days=1)

        carried = [{"id": uuid4(), "status": "open"}]
        mock_trades.get_carried_over_trades.return_value = carried

        result = await repos.get_carried_over_trades_for_date(today, day_start)

        assert result == carried
        mock_trades.get_carried_over_trades.assert_called_once_with(day_start, day_end)

    @pytest.mark.asyncio
    async def test_returns_empty_when_no_carried_over(self, mock_repos):
        """Should return empty list when no carried-over trades."""
        repos, mock_trades, mock_backtest_runs = mock_repos
        today = date(2026, 2, 12)
        day_start = datetime(2026, 2, 12, tzinfo=pytz.UTC)

        mock_trades.get_carried_over_trades.return_value = []

        result = await repos.get_carried_over_trades_for_date(today, day_start)

        assert result == []


class TestGetCarriedOverTradesForDateWithBacktest:
    """When a backtest exists, carried-over should use backtest effective state."""

    @pytest.mark.asyncio
    async def test_returns_backtest_carried_over_only_when_not_completed(self, mock_repos):
        """Running backtest (no completed_at) should return only backtest carried-over."""
        repos, mock_trades, mock_backtest_runs = mock_repos
        today = date(2026, 2, 12)
        day_start = datetime(2026, 2, 12, tzinfo=pytz.UTC)
        day_end = day_start + timedelta(days=1)

        run_id = uuid4()
        mock_backtest_runs.get_latest_for_date.return_value = {
            "id": run_id,
            "completed_at": None,
        }

        bt_trade = {"id": uuid4(), "status": "open", "backtest_run_id": run_id}
        mock_trades.get_carried_over_trades.return_value = [bt_trade]

        result = await repos.get_carried_over_trades_for_date(today, day_start)

        assert result == [bt_trade]
        mock_trades.get_carried_over_trades.assert_called_once_with(
            day_start, day_end, backtest_run_id=run_id
        )

    @pytest.mark.asyncio
    async def test_returns_backtest_plus_live_when_completed(self, mock_repos):
        """Completed backtest should return backtest + post-backtest live carried-over."""
        repos, mock_trades, mock_backtest_runs = mock_repos
        today = date(2026, 2, 12)
        day_start = datetime(2026, 2, 12, tzinfo=pytz.UTC)

        run_id = uuid4()
        completed_at = datetime(2026, 2, 12, 10, 0, 0, tzinfo=pytz.UTC)
        mock_backtest_runs.get_latest_for_date.return_value = {
            "id": run_id,
            "completed_at": completed_at,
        }

        bt_trade = {"id": uuid4(), "status": "open", "backtest_run_id": run_id}
        live_trade = {"id": uuid4(), "status": "open", "backtest_run_id": None}
        mock_trades.get_carried_over_trades.side_effect = [
            [bt_trade],  # backtest call
            [live_trade],  # post-backtest live call
        ]

        result = await repos.get_carried_over_trades_for_date(today, day_start)

        assert len(result) == 2
        assert result[0] == bt_trade
        assert result[1] == live_trade

        # Verify the two calls
        calls = mock_trades.get_carried_over_trades.call_args_list
        assert len(calls) == 2
        # First call: backtest trades
        assert calls[0].kwargs == {"backtest_run_id": run_id}
        # Second call: post-backtest live trades
        assert calls[1].kwargs == {"opened_after": completed_at}


class TestGetOpenPositionsCarriedInNoBacktest:
    """When no backtest exists, carried-in should query non-backtest trades."""

    @pytest.mark.asyncio
    async def test_returns_non_backtest_carried_in(self, mock_repos):
        """Should call get_open_trades_carried_in without backtest_run_id."""
        repos, mock_trades, mock_backtest_runs = mock_repos
        today = date(2026, 2, 17)
        day_start = datetime(2026, 2, 17, tzinfo=pytz.UTC)

        carried_in = [
            {
                "id": uuid4(),
                "status": "open",
                "opened_at": datetime(2026, 2, 16, 10, tzinfo=pytz.UTC),
            }
        ]
        mock_trades.get_open_trades_carried_in.return_value = carried_in

        result = await repos.get_open_positions_carried_in_for_date(today, day_start)

        assert result == carried_in
        mock_trades.get_open_trades_carried_in.assert_called_once_with(day_start)

    @pytest.mark.asyncio
    async def test_returns_empty_when_no_carried_in(self, mock_repos):
        """Should return empty list when no carried-in trades."""
        repos, mock_trades, mock_backtest_runs = mock_repos
        today = date(2026, 2, 17)
        day_start = datetime(2026, 2, 17, tzinfo=pytz.UTC)

        mock_trades.get_open_trades_carried_in.return_value = []

        result = await repos.get_open_positions_carried_in_for_date(today, day_start)

        assert result == []


class TestGetOpenPositionsCarriedInWithBacktest:
    """When a backtest exists, carried-in should use backtest effective state."""

    @pytest.mark.asyncio
    async def test_returns_backtest_carried_in_only_when_not_completed(self, mock_repos):
        """Running backtest (no completed_at) should return only backtest carried-in."""
        repos, mock_trades, mock_backtest_runs = mock_repos
        today = date(2026, 2, 17)
        day_start = datetime(2026, 2, 17, tzinfo=pytz.UTC)

        run_id = uuid4()
        mock_backtest_runs.get_latest_for_date.return_value = {
            "id": run_id,
            "completed_at": None,
        }

        bt_trade = {"id": uuid4(), "status": "open", "backtest_run_id": run_id}
        mock_trades.get_open_trades_carried_in.return_value = [bt_trade]

        result = await repos.get_open_positions_carried_in_for_date(today, day_start)

        assert result == [bt_trade]
        mock_trades.get_open_trades_carried_in.assert_called_once_with(
            day_start, backtest_run_id=run_id
        )

    @pytest.mark.asyncio
    async def test_returns_backtest_plus_live_when_completed(self, mock_repos):
        """Completed backtest should return backtest + post-backtest live carried-in."""
        repos, mock_trades, mock_backtest_runs = mock_repos
        today = date(2026, 2, 17)
        day_start = datetime(2026, 2, 17, tzinfo=pytz.UTC)

        run_id = uuid4()
        completed_at = datetime(2026, 2, 17, 10, 0, 0, tzinfo=pytz.UTC)
        mock_backtest_runs.get_latest_for_date.return_value = {
            "id": run_id,
            "completed_at": completed_at,
        }

        bt_trade = {"id": uuid4(), "status": "open", "backtest_run_id": run_id}
        live_trade = {"id": uuid4(), "status": "open", "backtest_run_id": None}
        mock_trades.get_open_trades_carried_in.side_effect = [
            [bt_trade],  # backtest call
            [live_trade],  # post-backtest live call
        ]

        result = await repos.get_open_positions_carried_in_for_date(today, day_start)

        assert len(result) == 2
        assert result[0] == bt_trade
        assert result[1] == live_trade

        # Verify the two calls
        calls = mock_trades.get_open_trades_carried_in.call_args_list
        assert len(calls) == 2
        # First call: backtest trades
        assert calls[0].kwargs == {"backtest_run_id": run_id}
        # Second call: post-backtest live trades
        assert calls[1].kwargs == {"opened_after": completed_at}
