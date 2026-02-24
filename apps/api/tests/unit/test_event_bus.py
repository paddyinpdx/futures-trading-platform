"""
Unit tests for EventBus skip_during_backtest mechanism.

Tests that handlers marked with skip_during_backtest=True are excluded
when the event bus is in backtest mode, and included in normal mode.
"""

import pytest

from events.bus import EventBus


class TestSkipDuringBacktest:
    """Test that skip_during_backtest handlers are filtered in backtest mode."""

    @pytest.mark.asyncio
    async def test_skip_during_backtest_handler_excluded_in_backtest_mode(self):
        """Handler with skip_during_backtest=True should NOT be called in backtest mode."""
        bus = EventBus()
        calls = []

        async def live_handler(event):
            calls.append("live")

        async def shared_handler(event):
            calls.append("shared")

        bus.subscribe("TestEvent", live_handler, skip_during_backtest=True)
        bus.subscribe("TestEvent", shared_handler)

        bus.set_backtest_mode(True)
        await bus.publish("TestEvent", {"data": 1})

        assert calls == ["shared"], f"Only shared handler should run, got {calls}"

    @pytest.mark.asyncio
    async def test_skip_during_backtest_handler_included_in_normal_mode(self):
        """Handler with skip_during_backtest=True should be called in normal mode."""
        bus = EventBus()
        calls = []

        async def live_handler(event):
            calls.append("live")

        async def shared_handler(event):
            calls.append("shared")

        bus.subscribe("TestEvent", live_handler, skip_during_backtest=True)
        bus.subscribe("TestEvent", shared_handler)

        # Normal mode (default) — both handlers should run
        await bus.publish("TestEvent", {"data": 1})

        assert "live" in calls, "Live handler should run in normal mode"
        assert "shared" in calls, "Shared handler should run in normal mode"

    @pytest.mark.asyncio
    async def test_toggling_backtest_mode_restores_handlers(self):
        """Disabling backtest mode should restore all handlers."""
        bus = EventBus()
        calls = []

        async def live_handler(event):
            calls.append("live")

        async def shared_handler(event):
            calls.append("shared")

        bus.subscribe("TestEvent", live_handler, skip_during_backtest=True)
        bus.subscribe("TestEvent", shared_handler)

        # Enable backtest mode
        bus.set_backtest_mode(True)
        await bus.publish("TestEvent", {"data": 1})
        assert calls == ["shared"]

        # Disable backtest mode
        calls.clear()
        bus.set_backtest_mode(False)
        await bus.publish("TestEvent", {"data": 2})

        assert "live" in calls, "Live handler should run after backtest mode disabled"
        assert "shared" in calls, "Shared handler should run after backtest mode disabled"

    @pytest.mark.asyncio
    async def test_all_handlers_skipped_produces_no_calls(self):
        """If all handlers for an event are skip_during_backtest, none should run."""
        bus = EventBus()
        calls = []

        async def handler_a(event):
            calls.append("a")

        async def handler_b(event):
            calls.append("b")

        bus.subscribe("TestEvent", handler_a, skip_during_backtest=True)
        bus.subscribe("TestEvent", handler_b, skip_during_backtest=True)

        bus.set_backtest_mode(True)
        await bus.publish("TestEvent", {"data": 1})

        assert calls == [], f"No handlers should run, got {calls}"
