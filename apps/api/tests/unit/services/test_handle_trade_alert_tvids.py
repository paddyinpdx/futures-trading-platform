"""
Unit tests for handle_trade_alert TVID propagation.

Tests the handler→service handoff — parser-level edge cases
are covered in test_tvid_parser.py.
"""

from unittest.mock import AsyncMock, patch

import pytest

from handlers.alerts import handle_trade_alert


@pytest.fixture
def call_handler():
    """Call handle_trade_alert with mocked TradeAlertService, return captured alert."""
    captured: dict = {}

    async def fake_store(alert, **kwargs):
        captured["alert"] = alert
        return "fake-id", True

    with patch("handlers.alerts.TradeAlertService") as MockService:
        instance = MockService.return_value
        instance.store_trade_alert = AsyncMock(side_effect=fake_store)

        async def _call(msg: str):
            await handle_trade_alert(msg, None, "fake_pool", None)
            return captured["alert"]

        yield _call


class TestFvgrevTvidPropagation:
    """handle_trade_alert must propagate alert_tvid and zone_tvid for FVGREV."""

    @pytest.mark.asyncio
    async def test_fvgrev_both_tvids_stored(self, call_handler):
        alert = await call_handler(
            "FVGREV|850400|MNQ1!|bearish|23388.5|Supply zone reversal|23416.5|23396.75|23444|23:56|034400"
        )
        assert alert.alert_tvid == "850400"
        assert alert.zone_tvid == "034400"
        assert alert.source == "FVGREV"
        assert alert.ticker == "MNQ"

    @pytest.mark.asyncio
    async def test_fvgrev_no_zone_tvid_when_absent(self, call_handler):
        alert = await call_handler(
            "FVGREV|850400|MNQ1!|bearish|23388.5|Supply zone reversal|23416.5|23396.75|23444|23:56"
        )
        assert alert.alert_tvid == "850400"
        assert alert.zone_tvid is None


class TestRevTvidPropagation:
    """handle_trade_alert must propagate alert_tvid for REV alerts."""

    @pytest.mark.asyncio
    async def test_rev_alert_tvid_stored(self, call_handler):
        alert = await call_handler(
            "REV|384729|MES|bullish|Engulfment|78|6950.25|6965.50|6948.00|6963.25"
        )
        assert alert.alert_tvid == "384729"
        assert alert.zone_tvid is None

    @pytest.mark.asyncio
    async def test_rev_without_tvid(self, call_handler):
        alert = await call_handler("REV|MES|bullish|Engulfment|78|6950.25|6965.50|6948.00|6963.25")
        assert alert.alert_tvid is None
        assert alert.zone_tvid is None
