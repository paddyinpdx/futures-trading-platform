"""Unit tests for the two new TradeService methods in the AR flow.

Covers:
  - create_limit_order_for_approval_required_trade_alert
      • happy path: creates pending_approval row, NO broker call, publishes
        TradePendingApprovalEvent, returns the action="opened" envelope.
      • raises when alert.price is missing (no proposed limit to seed).
      • respects qualification_result.adjusted_quantity clamp.

  - approve_pending_approval_trade
      • rejects trades not in pending_approval (404-flavored).
      • applies limit_price override before submission.
      • on broker failure (helper raises), reverts status pending → pending_approval
        (NOT cancelled — the operator must be able to retry).
      • happy path: promotes status, calls broker via the shared helper, returns
        the refreshed trade.

These tests stub the broker boundary (`_submit_limit_bracket_for_trade`) and
the bus, but exercise the real orchestration. Profile-resolution + price
lookup paths are deliberately stubbed since they're covered elsewhere; this
file focuses on the AR-specific decisions.
"""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from schemas.trading_profiles import (
    ExitSettings,
    PositionSettings,
    StopLossSettings,
)
from services.trading._qualification import TradeAlertQualificationResult
from services.trading.trade_service import TradeService


@pytest.fixture
def mock_repos():
    repos = MagicMock()
    repos.trading_profiles = AsyncMock()
    repos.trades = AsyncMock()
    return repos


@pytest.fixture
def mock_trade_service(mock_repos):
    service = MagicMock(spec=TradeService)
    service.repos = mock_repos
    service.trade_repo = mock_repos.trades
    service.system_config = MagicMock()
    service.system_config.live_trading = False
    service._ibkr = None  # disable broker invariant enforcement
    service._ibkr_mode = "NONE"
    service._trade_logger = AsyncMock()
    service._state_service = None
    return service


def _exit_settings_with_stop():
    return ExitSettings(stop_loss=StopLossSettings(initial=50.0))


def _patch_module_helpers():
    """Patch profile_config + account label + event bus so service body runs."""
    config_svc = MagicMock()
    config_svc.get_position_settings = AsyncMock(
        return_value=PositionSettings(ticker="MNQ", quantity=2)
    )
    bus = AsyncMock()

    return [
        patch(
            "services.trading.trade_service.get_profile_config_service",
            return_value=config_svc,
        ),
        patch(
            "services.trading.trade_service.get_trading_account_label",
            return_value="Paper",
        ),
        patch("services.trading.trade_service.get_event_bus", return_value=bus),
    ], bus


# =============================================================================
# create_limit_order_for_approval_required_trade_alert
# =============================================================================


class TestCreateLimitOrderForApprovalRequiredTradeAlert:
    @pytest.mark.asyncio
    async def test_happy_path_creates_pending_approval_no_broker_call(self, mock_trade_service):
        """Inside the AR window, the qualified alert produces a pending_approval
        row, publishes TradePendingApprovalEvent, and never touches the broker.
        """
        alert_id = uuid4()
        trade_id = uuid4()
        trade_dict = {
            "id": trade_id,
            "ticker": "MNQ",
            "direction": "long",
            "alert_source": "FVGREV",
        }
        mock_trade_service.trade_repo.create_pending_trade = AsyncMock(return_value=trade_dict)
        # Stub the resolver (covered by separate tests).
        mock_trade_service._resolve_exit_settings_from_config = MagicMock(
            return_value={"stop_loss": {"price": 21400.0, "initial": 50.0}}
        )
        mock_trade_service._resolve_tentative_targets = AsyncMock(return_value=None)

        patches, bus = _patch_module_helpers()
        with patches[0], patches[1], patches[2]:
            result = await TradeService.create_limit_order_for_approval_required_trade_alert(
                mock_trade_service,
                alert_id=alert_id,
                alert={
                    "ticker": "MNQ",
                    "source": "FVGREV",
                    "direction": "long",
                    "price": Decimal("21450.00"),
                },
                exit_settings_config=_exit_settings_with_stop(),
            )

        # Repo was called with status="pending_approval" — the central invariant.
        create_call = mock_trade_service.trade_repo.create_pending_trade.await_args
        assert create_call.kwargs.get("status") == "pending_approval", (
            f"Trade must be created with status='pending_approval'; got kwargs={create_call.kwargs}"
        )

        # Broker boundary must NOT have been called.
        mock_trade_service._submit_limit_bracket_for_trade.assert_not_called()
        # placement helper must not be called either (defense in depth)
        if hasattr(mock_trade_service, "_place_broker_orders_for_trade"):
            mock_trade_service._place_broker_orders_for_trade.assert_not_called()

        # Event published: TradePendingApprovalEvent.
        bus.publish.assert_awaited_once()
        name, event = bus.publish.await_args.args
        assert name == "TradePendingApprovalEvent", (
            f"Expected TradePendingApprovalEvent, got {name!r}"
        )
        assert event.trade is trade_dict
        assert event.alert_source == "FVGREV"

        # Result envelope shape matches the MKT-path sibling.
        assert result["action"] == "opened"
        assert result["trade_id"] == str(trade_id)
        assert result["alert_id"] == str(alert_id)

    @pytest.mark.asyncio
    async def test_raises_when_alert_price_missing(self, mock_trade_service):
        """No alert price → no proposed limit → must raise, not silently default."""
        mock_trade_service.trade_repo.create_pending_trade = AsyncMock()

        patches, _bus = _patch_module_helpers()
        with patches[0], patches[1], patches[2]:
            with pytest.raises(ValueError, match="alert.price required"):
                await TradeService.create_limit_order_for_approval_required_trade_alert(
                    mock_trade_service,
                    alert_id=uuid4(),
                    alert={
                        "ticker": "MNQ",
                        "source": "FVGREV",
                        "direction": "long",
                        "price": None,
                    },
                    exit_settings_config=_exit_settings_with_stop(),
                )

        # No row created.
        mock_trade_service.trade_repo.create_pending_trade.assert_not_called()

    @pytest.mark.asyncio
    async def test_qualification_adjusted_quantity_clamps_size(self, mock_trade_service):
        """The qualifier may pass adjusted_quantity (slot-aware sizing).
        The AR path must respect that clamp."""
        trade_dict = {"id": uuid4(), "ticker": "MNQ", "direction": "long"}
        mock_trade_service.trade_repo.create_pending_trade = AsyncMock(return_value=trade_dict)
        mock_trade_service._resolve_exit_settings_from_config = MagicMock(
            return_value={"stop_loss": {"price": 21400.0, "initial": 50.0}}
        )
        mock_trade_service._resolve_tentative_targets = AsyncMock(return_value=None)

        patches, _bus = _patch_module_helpers()
        # Profile size = 2 (from _patch_module_helpers PositionSettings). Cap to 1.
        qual_result = TradeAlertQualificationResult(action="trade", tags=[], adjusted_quantity=1)
        with patches[0], patches[1], patches[2]:
            await TradeService.create_limit_order_for_approval_required_trade_alert(
                mock_trade_service,
                alert_id=uuid4(),
                alert={
                    "ticker": "MNQ",
                    "source": "FVGREV",
                    "direction": "long",
                    "price": Decimal("21450.00"),
                },
                qualification_result=qual_result,
                exit_settings_config=_exit_settings_with_stop(),
            )

        create_call = mock_trade_service.trade_repo.create_pending_trade.await_args
        trade_data = create_call.args[0]
        assert trade_data["quantity"] == 1, (
            f"adjusted_quantity=1 must clamp the profile quantity (2) down to 1; "
            f"got {trade_data['quantity']}"
        )


# =============================================================================
# approve_pending_approval_trade
# =============================================================================


class TestApprovePendingApprovalTrade:
    def _stub_state_service(self, mock_trade_service):
        """approve_pending_approval_trade lazy-inits _state_service from
        TradeStateService(trade_repo, get_event_bus()). The test bypasses that
        construction by pre-stubbing the attribute."""
        state = MagicMock()
        state.promote_pending_approval_to_pending = AsyncMock()
        mock_trade_service._state_service = state
        return state

    @pytest.mark.asyncio
    async def test_rejects_trade_not_in_pending_approval(self, mock_trade_service):
        trade_id = uuid4()
        mock_trade_service.trade_repo.get_trade_by_id = AsyncMock(
            return_value={"id": trade_id, "status": "open"}
        )
        self._stub_state_service(mock_trade_service)

        with pytest.raises(ValueError, match="not 'pending_approval'"):
            await TradeService.approve_pending_approval_trade(mock_trade_service, trade_id)

        # State service must NOT have been invoked.
        mock_trade_service._state_service.promote_pending_approval_to_pending.assert_not_called()
        mock_trade_service._submit_limit_bracket_for_trade.assert_not_called()

    @pytest.mark.asyncio
    async def test_rejects_negative_limit_price_override(self, mock_trade_service):
        trade_id = uuid4()
        mock_trade_service.trade_repo.get_trade_by_id = AsyncMock(
            return_value={"id": trade_id, "status": "pending_approval"}
        )
        self._stub_state_service(mock_trade_service)

        with pytest.raises(ValueError, match="must be positive"):
            await TradeService.approve_pending_approval_trade(
                mock_trade_service, trade_id, limit_price_override=-50.0
            )

    @pytest.mark.asyncio
    async def test_happy_path_promotes_and_submits_bracket(self, mock_trade_service):
        trade_id = uuid4()
        pa_row = {
            "id": trade_id,
            "status": "pending_approval",
            "entry_price": Decimal("21450.00"),
            "exit_settings": {"stop_loss": {"price": 21400.0, "initial": 50.0}},
            "alert_source": "FVGREV",
        }
        promoted_row = {**pa_row, "status": "pending"}
        refreshed_row = {**promoted_row, "limit_price": Decimal("21450.00")}

        mock_trade_service.trade_repo.get_trade_by_id = AsyncMock(return_value=pa_row)
        state = self._stub_state_service(mock_trade_service)
        state.promote_pending_approval_to_pending = AsyncMock(return_value=promoted_row)
        mock_trade_service._submit_limit_bracket_for_trade = AsyncMock(return_value=refreshed_row)

        result = await TradeService.approve_pending_approval_trade(mock_trade_service, trade_id)

        # State flip happened via the chokepoint.
        state.promote_pending_approval_to_pending.assert_awaited_once_with(
            trade_id, alert_source="FVGREV"
        )
        # Broker submission with cancel_on_failure=False — the AR-specific contract.
        submit_call = mock_trade_service._submit_limit_bracket_for_trade.await_args
        assert submit_call.kwargs.get("cancel_on_failure") is False, (
            "AR approval path must NOT cancel on broker failure (must roll back to "
            f"pending_approval). Got cancel_on_failure={submit_call.kwargs.get('cancel_on_failure')}"
        )
        assert submit_call.kwargs.get("limit_price") == 21450.0
        assert result is refreshed_row

    @pytest.mark.asyncio
    async def test_limit_price_override_updates_entry_price_first(self, mock_trade_service):
        trade_id = uuid4()
        pa_row = {
            "id": trade_id,
            "status": "pending_approval",
            "entry_price": Decimal("21450.00"),
            "exit_settings": {"stop_loss": {"price": 21400.0, "initial": 50.0}},
            "alert_source": "FVGREV",
        }
        # After override applied: entry_price = 21425.50
        updated_row = {**pa_row, "entry_price": Decimal("21425.50")}
        promoted_row = {**updated_row, "status": "pending"}

        mock_trade_service.trade_repo.get_trade_by_id = AsyncMock(return_value=pa_row)
        mock_trade_service.trade_repo.update_pending_approval_entry_price = AsyncMock(
            return_value=updated_row
        )
        state = self._stub_state_service(mock_trade_service)
        state.promote_pending_approval_to_pending = AsyncMock(return_value=promoted_row)
        mock_trade_service._submit_limit_bracket_for_trade = AsyncMock(
            return_value={**promoted_row, "limit_price": Decimal("21425.50")}
        )

        await TradeService.approve_pending_approval_trade(
            mock_trade_service, trade_id, limit_price_override=21425.50
        )

        # Override was applied as a Decimal via the CAS-guarded repo helper.
        mock_trade_service.trade_repo.update_pending_approval_entry_price.assert_awaited_once_with(
            trade_id, Decimal("21425.50")
        )
        # The override price flows through to the broker call.
        submit_call = mock_trade_service._submit_limit_bracket_for_trade.await_args
        assert submit_call.kwargs.get("limit_price") == 21425.50

    @pytest.mark.asyncio
    async def test_broker_failure_rolls_back_to_pending_approval_not_cancelled(
        self, mock_trade_service
    ):
        """The central AR rollback invariant: if broker rejects placement,
        the row goes back to pending_approval so the operator can retry.
        It must NOT be cancelled (that's the manual-pending behavior)."""
        trade_id = uuid4()
        pa_row = {
            "id": trade_id,
            "status": "pending_approval",
            "entry_price": Decimal("21450.00"),
            "exit_settings": {"stop_loss": {"price": 21400.0, "initial": 50.0}},
            "alert_source": "FVGREV",
        }
        promoted_row = {**pa_row, "status": "pending"}

        mock_trade_service.trade_repo.get_trade_by_id = AsyncMock(return_value=pa_row)
        mock_trade_service.trade_repo.revert_pending_to_pending_approval = AsyncMock(
            return_value={**pa_row}  # reverted successfully
        )
        mock_trade_service.trade_repo.cancel_trade = AsyncMock()
        state = self._stub_state_service(mock_trade_service)
        state.promote_pending_approval_to_pending = AsyncMock(return_value=promoted_row)
        mock_trade_service._submit_limit_bracket_for_trade = AsyncMock(
            side_effect=RuntimeError("broker rejected")
        )

        with pytest.raises(RuntimeError, match="broker rejected"):
            await TradeService.approve_pending_approval_trade(mock_trade_service, trade_id)

        # The rollback was issued.
        mock_trade_service.trade_repo.revert_pending_to_pending_approval.assert_awaited_once_with(
            trade_id
        )
        # And the row was NOT cancelled (the AR contract — operator retries).
        mock_trade_service.trade_repo.cancel_trade.assert_not_called()

    @pytest.mark.asyncio
    async def test_cas_miss_on_promotion_raises(self, mock_trade_service):
        """If a concurrent cancel/approve flipped the row out of pending_approval
        between our status check and the promotion CAS, surface as ValueError —
        the operator's request raced and they need feedback."""
        trade_id = uuid4()
        pa_row = {
            "id": trade_id,
            "status": "pending_approval",
            "entry_price": Decimal("21450.00"),
            "exit_settings": {},
            "alert_source": None,
        }
        mock_trade_service.trade_repo.get_trade_by_id = AsyncMock(return_value=pa_row)
        state = self._stub_state_service(mock_trade_service)
        state.promote_pending_approval_to_pending = AsyncMock(return_value=None)  # CAS miss

        with pytest.raises(ValueError, match="moved out of"):
            await TradeService.approve_pending_approval_trade(mock_trade_service, trade_id)

        # No broker call when the state flip didn't happen.
        mock_trade_service._submit_limit_bracket_for_trade.assert_not_called()
