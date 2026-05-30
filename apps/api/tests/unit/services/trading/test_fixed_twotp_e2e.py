"""
End-to-end integration test for fixed two-target TP.

Verifies the full chain through `_create_trade`:
    FVGREV alert → _resolve_exit_settings_from_config
                 → build_fixed_twotp_targets
                 → trade row exit_settings JSONB has targets[0..1] at the
                   expected fixed-pt distances from entry.

Uses the ephemeral testcontainer Postgres (no Docker stack required) +
mocked price provider + mocked ProfileConfigService — same pattern as
test_overnight_qty_clamp.py.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from context import TimeContext
from domain.types import ParsedTradeAlertDict
from schemas.system_config import SystemConfig
from services.trading.trade_logger import disable_skip_mode, enable_skip_mode
from services.trading.trade_service import TradeService
from tests.unit.conftest import PT


_CONFIG = SystemConfig()


@pytest.fixture(autouse=True)
def _skip_trade_logs():
    enable_skip_mode()
    yield
    disable_skip_mode()


def _mock_profile_service() -> MagicMock:
    svc = MagicMock()
    mgmt = MagicMock()
    mgmt.max_open_contracts_overnight = None
    mgmt.max_open_contracts_rth = 10
    mgmt.daily_loss_limit = None
    mgmt.allow_opening_trades_during_extended_hours = True
    svc.get_management_settings = AsyncMock(return_value=mgmt)
    svc.get_position_settings = AsyncMock(return_value=MagicMock(ticker="MNQ", quantity=2))
    svc.system_config = _CONFIG
    return svc


def _fvgrev_alert(direction: str, price: float) -> ParsedTradeAlertDict:
    return cast(
        ParsedTradeAlertDict,
        {
            "ticker": "MNQ",
            "direction": direction,
            "source": "FVGREV",
            "price": price,
            "metadata": {"confirm_time": "10:00"},
        },
    )


def _fixed_twotp_exit_settings(tp1_pts: float = 60.0, tp2_pts: float = 100.0) -> dict:
    """Profile exit_settings dict with fixed_twotp enabled (KL TP disabled)."""
    return {
        "stop_loss": {"initial": 130.0},
        "take_profit": {
            "min_level_distance_points": 30.0,
            "key_level": {"enabled": False, "max_targets": 1, "distribution": [100]},
            "remainder": {"enabled": False, "points": 40.0},
            "fixed_twotp": {
                "enabled": True,
                "tp1_pts": tp1_pts,
                "tp1_qty": 1,
                "tp2_pts": tp2_pts,
                "tp2_qty": 1,
            },
        },
    }


@pytest.mark.asyncio
async def test_fixed_twotp_long_end_to_end(db):
    """Bullish FVGREV alert → trade row has targets at entry+60 / entry+100."""
    service = TradeService(db, _CONFIG)
    mock_pp = MagicMock()
    mock_pp.get_price = AsyncMock(return_value=30240.0)
    service.price_provider = mock_pp

    rth_time = PT.localize(datetime(2026, 3, 3, 10, 0))
    tc = TimeContext(ticker="MNQ", current_time=rth_time)

    alert = _fvgrev_alert("bullish", price=30240.0)

    with patch(
        "services.trading.trade_service.get_profile_config_service",
        return_value=_mock_profile_service(),
    ):
        trade = await service._create_trade(
            None,
            alert,
            ticker="MNQ",
            time_context=tc,
            exit_settings_config=_fixed_twotp_exit_settings(),
        )

    assert trade is not None
    raw = trade["exit_settings"]
    es = json.loads(raw) if isinstance(raw, str) else raw

    targets_sorted = sorted(es["targets"], key=lambda t: t["points"])
    assert len(targets_sorted) == 2
    # entry 30240 + 60 = 30300
    assert targets_sorted[0]["level_price"] == pytest.approx(30300.0)
    assert targets_sorted[0]["points"] == pytest.approx(60.0)
    assert targets_sorted[0]["quantity"] == 1
    assert targets_sorted[0]["level"] == "fixed_tp1"
    # entry 30240 + 100 = 30340
    assert targets_sorted[1]["level_price"] == pytest.approx(30340.0)
    assert targets_sorted[1]["points"] == pytest.approx(100.0)
    assert targets_sorted[1]["quantity"] == 1
    assert targets_sorted[1]["level"] == "fixed_tp2"

    # SL falls back to standard initial-pts resolution since zone-anchor was removed.
    assert es["stop_loss"]["price"] == pytest.approx(30110.0)  # 30240 - 130


@pytest.mark.asyncio
async def test_fixed_twotp_short_end_to_end(db):
    """Bearish FVGREV alert → targets at entry-60 / entry-100."""
    service = TradeService(db, _CONFIG)
    mock_pp = MagicMock()
    mock_pp.get_price = AsyncMock(return_value=30240.75)
    service.price_provider = mock_pp

    rth_time = PT.localize(datetime(2026, 3, 3, 10, 0))
    tc = TimeContext(ticker="MNQ", current_time=rth_time)

    alert = _fvgrev_alert("bearish", price=30240.75)

    with patch(
        "services.trading.trade_service.get_profile_config_service",
        return_value=_mock_profile_service(),
    ):
        trade = await service._create_trade(
            None,
            alert,
            ticker="MNQ",
            time_context=tc,
            exit_settings_config=_fixed_twotp_exit_settings(),
        )

    raw = trade["exit_settings"]
    es = json.loads(raw) if isinstance(raw, str) else raw

    targets_sorted = sorted(es["targets"], key=lambda t: t["points"])
    # short: TPs below entry
    assert targets_sorted[0]["level_price"] == pytest.approx(30180.75)  # 30240.75 - 60
    assert targets_sorted[1]["level_price"] == pytest.approx(30140.75)  # 30240.75 - 100
