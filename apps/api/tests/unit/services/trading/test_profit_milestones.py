"""Profit-milestone P1 push notifications.

The first time an open trade's unrealized profit crosses each configured points
milestone, fire a single P1 push that bypasses the overnight quiet-window
downgrade. One push per tick for the highest newly-crossed level; idempotent per
trade; long/short aware; live-only (the caller gates on time_context).
"""

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from schemas.system_config import SystemConfig
from services.trading.trade_monitoring_service import TradeMonitoringService


def _service(thresholds=None) -> TradeMonitoringService:
    cfg = (
        SystemConfig()
        if thresholds is None
        else SystemConfig(profit_milestone_thresholds=thresholds)
    )
    return TradeMonitoringService(MagicMock(), cfg)


def _trade(direction="long", entry=20000.0, tid=None):
    return {
        "id": tid or uuid4(),
        "ticker": "MNQ",
        "direction": direction,
        "entry_price": entry,
        "alert_source": "FVGREV",
    }


@pytest.fixture
def push(monkeypatch):
    """Mock the lazily-imported send_push (patched on the module attribute)."""
    mock = AsyncMock()
    monkeypatch.setattr("services.pushover_service.send_push", mock)
    return mock


class TestProfitMilestones:
    @pytest.mark.asyncio
    async def test_no_push_below_first_threshold(self, push):
        await _service()._check_profit_milestones(_trade(entry=20000.0), "MNQ", 20050.0)  # +50
        push.assert_not_called()

    @pytest.mark.asyncio
    async def test_fires_p1_with_bypass_at_first_milestone(self, push):
        await _service()._check_profit_milestones(_trade(entry=20000.0), "MNQ", 20100.0)  # +100
        push.assert_awaited_once()
        kwargs = push.await_args.kwargs
        assert "+100 pts" in kwargs["title"]
        assert kwargs["priority"] == 1
        assert kwargs["bypass_quiet_downgrade"] is True
        assert kwargs["channel"] == "trades"

    @pytest.mark.asyncio
    async def test_fires_once_per_threshold_not_per_tick(self, push):
        svc = _service()
        t = _trade(entry=20000.0)
        await svc._check_profit_milestones(t, "MNQ", 20160.0)  # +160 → crosses 150
        await svc._check_profit_milestones(t, "MNQ", 20170.0)  # +170 → 150 already fired
        assert push.await_count == 1

    @pytest.mark.asyncio
    async def test_highest_newly_crossed_is_one_push(self, push):
        # A gap straight to +260 crosses 150/200/250 at once → a single push for 250.
        await _service()._check_profit_milestones(_trade(entry=20000.0), "MNQ", 20260.0)
        push.assert_awaited_once()
        assert "+250 pts" in push.await_args.kwargs["title"]

    @pytest.mark.asyncio
    async def test_each_new_level_fires_as_reached(self, push):
        svc = _service()
        t = _trade(entry=20000.0)
        await svc._check_profit_milestones(t, "MNQ", 20150.0)  # 150
        await svc._check_profit_milestones(t, "MNQ", 20200.0)  # 200
        await svc._check_profit_milestones(t, "MNQ", 20250.0)  # 250
        assert push.await_count == 3

    @pytest.mark.asyncio
    async def test_pullback_does_not_refire(self, push):
        svc = _service()
        t = _trade(entry=20000.0)
        await svc._check_profit_milestones(t, "MNQ", 20200.0)  # +200 → fires 150,200
        await svc._check_profit_milestones(t, "MNQ", 20120.0)  # pulled back to +120
        await svc._check_profit_milestones(t, "MNQ", 20210.0)  # back to +210, nothing new
        assert push.await_count == 1  # only the initial +200 push

    @pytest.mark.asyncio
    async def test_short_direction(self, push):
        # short entry 20000, price 19800 → +200 profit
        await _service()._check_profit_milestones(
            _trade(direction="short", entry=20000.0), "MNQ", 19800.0
        )
        push.assert_awaited_once()
        assert "+200 pts" in push.await_args.kwargs["title"]

    @pytest.mark.asyncio
    async def test_empty_thresholds_no_push(self, push):
        await _service(thresholds=[])._check_profit_milestones(
            _trade(entry=20000.0), "MNQ", 21000.0
        )
        push.assert_not_called()

    @pytest.mark.asyncio
    async def test_state_is_per_trade(self, push):
        svc = _service()
        a, b = _trade(entry=20000.0), _trade(entry=20000.0)
        await svc._check_profit_milestones(a, "MNQ", 20150.0)
        await svc._check_profit_milestones(b, "MNQ", 20150.0)
        assert push.await_count == 2  # distinct trades each fire their own 150
