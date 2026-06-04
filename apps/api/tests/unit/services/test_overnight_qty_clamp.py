"""
Tests for the overnight quantity clamp in _create_trade.

Covers the safety net that protects against paths bypassing the qualifier's
Stage-9 reduction (pending-trade triggers, manual trades, etc.) from opening
more contracts than max_open_contracts_overnight allows when outside RTH.
"""

from datetime import datetime
from typing import cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from context import TimeContext
from domain.types import ParsedTradeAlertDict, TradeRow
from schemas.system_config import SystemConfig
from services.trading.trade_logger import disable_skip_mode, enable_skip_mode
from services.trading.trade_service import TradeService
from tests.unit.conftest import PT, insert_test_trade


_CONFIG = SystemConfig()


@pytest.fixture(autouse=True)
def _skip_trade_logs():
    enable_skip_mode()
    yield
    disable_skip_mode()


def _mock_mgmt(max_overnight: int | None) -> MagicMock:
    m = MagicMock()
    m.max_open_contracts_overnight = max_overnight
    m.max_open_contracts_rth = 10
    m.daily_loss_limit = None
    m.allow_opening_trades_during_extended_hours = True
    return m


def _mock_profile_service(max_overnight: int | None) -> MagicMock:
    from tests.unit.conftest import make_profile_settings

    svc = MagicMock()
    svc.get_management_settings = AsyncMock(return_value=_mock_mgmt(max_overnight))
    svc.get_position_settings = AsyncMock(return_value=MagicMock(ticker="MES", quantity=4))
    # The direction-change close-matrix reads qualification.alert_types from here.
    svc.get_profile_settings = AsyncMock(return_value=make_profile_settings(ticker="MES"))
    svc.system_config = _CONFIG
    return svc


async def _call_create_trade(
    service: TradeService,
    qty_override: int,
    current_time_pt: datetime,
) -> TradeRow:
    """Call _create_trade with an ON-session time context and minimal mocks."""
    mock_pp = MagicMock()
    mock_pp.get_price = AsyncMock(return_value=6000.0)
    service.price_provider = mock_pp

    tc = TimeContext(ticker="MES", current_time=current_time_pt)

    alert: ParsedTradeAlertDict = cast(
        ParsedTradeAlertDict,
        {
            "ticker": "MES",
            # Alerts carry bullish/bearish (mapped to long/short on the row). Using
            # the realistic value matters now that the overnight safety net runs
            # AFTER the direction-change close: opposite_direction is derived from
            # this, so "long" here would mis-identify same-direction opens.
            "direction": "bullish",
            "source": "REV",
            "price": 6000.0,
        },
    )
    return await service._create_trade(
        None,  # alert_id
        alert,
        ticker="MES",
        time_context=tc,
        quantity_override=qty_override,
        exit_settings_config={"stop_loss": {"initial": 50.0}},
    )


# =============================================================================
# Tests
# =============================================================================


class TestOvernightQtyClamp:
    """Pre-trade clamp when opening outside RTH with a lower overnight cap."""

    @pytest.mark.asyncio
    async def test_clamp_reduces_qty_to_available_slots(self, db):
        """qty=4 with max_overnight=3 and 0 open → opens 3 contracts."""
        service = TradeService(db, _CONFIG)

        # 22:00 PT on a Tuesday → well into ON session
        on_time = PT.localize(datetime(2026, 3, 3, 22, 0))

        with patch(
            "services.trading.trade_service.get_profile_config_service",
            return_value=_mock_profile_service(max_overnight=3),
        ):
            trade = await _call_create_trade(service, qty_override=4, current_time_pt=on_time)

        assert trade is not None
        assert trade["initial_quantity"] == 3

    @pytest.mark.asyncio
    async def test_clamp_considers_already_open_contracts(self, db):
        """qty=4, max_overnight=3, 2 already open → opens 1."""
        service = TradeService(db, _CONFIG)

        # Two existing open contracts
        await insert_test_trade(
            db,
            direction="long",
            entry_price=5990.0,
            quantity=2,
            remaining_quantity=2,
            status="open",
            exit_settings="{}",
        )

        on_time = PT.localize(datetime(2026, 3, 3, 22, 0))

        with patch(
            "services.trading.trade_service.get_profile_config_service",
            return_value=_mock_profile_service(max_overnight=3),
        ):
            trade = await _call_create_trade(service, qty_override=4, current_time_pt=on_time)

        assert trade["initial_quantity"] == 1

    @pytest.mark.asyncio
    async def test_raises_when_overnight_cap_exhausted(self, db):
        """qty=4, max_overnight=3, 3 already open → raises."""
        service = TradeService(db, _CONFIG)

        await insert_test_trade(
            db,
            direction="long",
            entry_price=5990.0,
            quantity=3,
            remaining_quantity=3,
            status="open",
            exit_settings="{}",
        )

        on_time = PT.localize(datetime(2026, 3, 3, 22, 0))

        with patch(
            "services.trading.trade_service.get_profile_config_service",
            return_value=_mock_profile_service(max_overnight=3),
        ):
            with pytest.raises(ValueError, match="Overnight cap exhausted"):
                await _call_create_trade(service, qty_override=4, current_time_pt=on_time)

    @pytest.mark.asyncio
    async def test_overnight_reversal_at_cap_opens_after_closing_opposing(self, db):
        """Overnight, full book but ALL opposing: a reversal closes the opposing
        (net-neutral) and opens — must NOT raise 'cap exhausted'. The safety net
        observes the post-close book, so the freed slots are available. RED before
        the move-after-close fix (it raised on the pre-close direction-blind count)."""
        service = TradeService(db, _CONFIG)

        # Full book = 3 SHORT contracts, opposing the incoming long. A REV opener
        # closes all opposing (closeable_opposing_sources → None).
        await insert_test_trade(
            db,
            direction="short",
            entry_price=6010.0,
            quantity=3,
            remaining_quantity=3,
            status="open",
            exit_settings="{}",
        )

        on_time = PT.localize(datetime(2026, 3, 3, 22, 0))

        with patch(
            "services.trading.trade_service.get_profile_config_service",
            return_value=_mock_profile_service(max_overnight=3),
        ):
            trade = await _call_create_trade(service, qty_override=3, current_time_pt=on_time)

        # Opposing short was closed first → all 3 slots free → opens full 3.
        assert trade is not None
        assert trade["initial_quantity"] == 3

    @pytest.mark.asyncio
    async def test_no_clamp_during_rth(self, db):
        """During RTH, overnight cap does not apply regardless of its value."""
        service = TradeService(db, _CONFIG)

        # 10:00 PT on a Tuesday — inside RTH
        rth_time = PT.localize(datetime(2026, 3, 3, 10, 0))

        with patch(
            "services.trading.trade_service.get_profile_config_service",
            return_value=_mock_profile_service(max_overnight=3),
        ):
            trade = await _call_create_trade(service, qty_override=4, current_time_pt=rth_time)

        # RTH: qty stays at 4 (overnight cap not applied)
        assert trade["initial_quantity"] == 4

    @pytest.mark.asyncio
    async def test_no_clamp_when_overnight_cap_not_set(self, db):
        """If max_open_contracts_overnight is None, opening outside RTH is unrestricted."""
        service = TradeService(db, _CONFIG)

        on_time = PT.localize(datetime(2026, 3, 3, 22, 0))

        with patch(
            "services.trading.trade_service.get_profile_config_service",
            return_value=_mock_profile_service(max_overnight=None),
        ):
            trade = await _call_create_trade(service, qty_override=4, current_time_pt=on_time)

        assert trade["initial_quantity"] == 4
