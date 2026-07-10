"""
Nothing watched price to see whether the opening gap closed.

`gaps.filled_at` was written only by store_gap's retire-the-previous UPDATE, so it
meant "a later session started", not "price reached the level". On 2026-07-09 MES's
gap filled at 07:16 and MNQ's never filled at all — both were stamped 11:40:01, the
moment a redelivered KDL payload arrived. GET /gaps/active reported both as open.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from subscribers.gap_fill_subscriber import GapFillSubscriber


def _event(ticker: str = "MES", price: float = 7530.0, **kw):
    return SimpleNamespace(
        ticker=ticker,
        price=price,
        time_context=kw.get("time_context"),
        backtest_run_id=kw.get("backtest_run_id"),
    )


@pytest.fixture
def repo():
    r = SimpleNamespace(mark_filled_gaps=AsyncMock(return_value=[]))
    with patch("subscribers.gap_fill_subscriber.AlertRepository", return_value=r):
        yield r


def _sub():
    return GapFillSubscriber(get_db_pool=lambda: SimpleNamespace())


class TestGapFillSubscriber:
    @pytest.mark.asyncio
    async def test_forwards_ticker_and_price(self, repo):
        await _sub().handle(_event("MES", 7530.0))
        repo.mark_filled_gaps.assert_awaited_once_with("MES", 7530.0)

    @pytest.mark.asyncio
    async def test_skips_backtest_replay(self, repo):
        """`gaps` has no backtest_run_id, so a replay's writes would corrupt live state."""
        await _sub().handle(_event(backtest_run_id="abc"))
        await _sub().handle(_event(time_context=object()))
        repo.mark_filled_gaps.assert_not_called()

    @pytest.mark.asyncio
    async def test_skips_when_pool_is_absent(self, repo):
        await GapFillSubscriber(get_db_pool=lambda: None).handle(_event())
        repo.mark_filled_gaps.assert_not_called()

    @pytest.mark.asyncio
    async def test_throttles_per_ticker(self, repo):
        sub = _sub()
        for _ in range(5):
            await sub.handle(_event("MES", 7530.0))
        assert repo.mark_filled_gaps.await_count == 1, "ticks inside the interval are dropped"

    @pytest.mark.asyncio
    async def test_throttle_is_per_ticker_not_global(self, repo):
        """MES and MNQ tick interleaved; one must not starve the other."""
        sub = _sub()
        await sub.handle(_event("MES", 7530.0))
        await sub.handle(_event("MNQ", 29615.5))
        assert repo.mark_filled_gaps.await_count == 2

    @pytest.mark.asyncio
    async def test_normalizes_the_ticker(self, repo):
        await _sub().handle(_event("MES1!", 7530.0))
        assert repo.mark_filled_gaps.await_args[0][0] == "MES"

    @pytest.mark.asyncio
    async def test_a_db_failure_never_kills_the_price_path(self, repo):
        repo.mark_filled_gaps.side_effect = RuntimeError("connection reset")
        await _sub().handle(_event())  # must not raise
