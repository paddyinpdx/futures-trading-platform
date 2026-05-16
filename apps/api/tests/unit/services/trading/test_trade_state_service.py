"""Unit tests for TradeStateService — pub/sub chokepoint behavior.

Every public verb pairs the DB mutation with publication of the corresponding
event. INV-9 in test_bracket_invariants.py enforces this structurally at the
AST level; these tests pin the runtime behavior:

- Happy path: repo returns the mutated row → service publishes the event.
- CAS miss: repo returns None → service does NOT publish (no false event).
- Fetch-after-write verbs (enter_closing, revert_closing, cancel) only
  publish when the post-write row reflects the intended state.
- Exceptions from the repo propagate (the chokepoint is not a swallow point).

Post-migration 145: `transition_bracket` was removed (bracket state is now
derived — see test_bracket_state_derivation.py). `enter_closing` no longer
takes `initiated_at` (the "when did closing start" timestamp lives on the
keryx_orders exit-leg row). `cancel` no longer takes `terminal_status`
(the status enum collapsed; 'expired'/'invalidated' both fold into
'cancelled' with `reason` carrying the distinction).

These tests do not touch the DB — TradeRepository and EventBus are mocked.
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from events import EventBus
from services.trading.trade_state_service import TradeStateService


def _make_service() -> tuple[TradeStateService, MagicMock, MagicMock]:
    repo = MagicMock()
    repo.activate_pending_to_open = AsyncMock()
    repo.activate_pending_approval_to_pending = AsyncMock()
    repo.set_closing = AsyncMock()
    repo.revert_closing = AsyncMock()
    repo.cancel_trade = AsyncMock()
    repo.get_trade_by_id = AsyncMock()
    bus = MagicMock(spec=EventBus)
    bus.publish = AsyncMock()
    svc = TradeStateService(repo, bus)
    return svc, repo, bus


# =============================================================================
# promote_pending_to_open
# =============================================================================


@pytest.mark.asyncio
async def test_promote_pending_to_open_publishes_on_success():
    svc, repo, bus = _make_service()
    trade_id = uuid4()
    row = {"id": str(trade_id), "status": "open", "ticker": "MNQ"}
    repo.activate_pending_to_open.return_value = row

    result = await svc.promote_pending_to_open(trade_id, alert_source="FVGREV")

    assert result is row
    repo.activate_pending_to_open.assert_awaited_once_with(trade_id)
    bus.publish.assert_awaited_once()
    name, event = bus.publish.await_args.args
    assert name == "TradePromotedToOpenEvent"
    assert event.trade is row
    assert event.alert_source == "FVGREV"


@pytest.mark.asyncio
async def test_promote_pending_to_open_does_not_publish_on_cas_miss():
    svc, repo, bus = _make_service()
    repo.activate_pending_to_open.return_value = None

    result = await svc.promote_pending_to_open(uuid4())

    assert result is None
    bus.publish.assert_not_called()


@pytest.mark.asyncio
async def test_promote_pending_to_open_propagates_repo_exception():
    svc, repo, bus = _make_service()
    repo.activate_pending_to_open.side_effect = RuntimeError("DB down")

    with pytest.raises(RuntimeError, match="DB down"):
        await svc.promote_pending_to_open(uuid4())
    bus.publish.assert_not_called()


# =============================================================================
# promote_pending_approval_to_pending
# =============================================================================


@pytest.mark.asyncio
async def test_promote_pending_approval_to_pending_publishes_on_success():
    svc, repo, bus = _make_service()
    trade_id = uuid4()
    row = {"id": str(trade_id), "status": "pending", "ticker": "MNQ"}
    repo.activate_pending_approval_to_pending.return_value = row

    result = await svc.promote_pending_approval_to_pending(trade_id, alert_source="FVGREV")

    assert result is row
    repo.activate_pending_approval_to_pending.assert_awaited_once_with(trade_id)
    bus.publish.assert_awaited_once()
    name, event = bus.publish.await_args.args
    assert name == "TradePendingEvent"
    assert event.trade is row
    assert event.alert_source == "FVGREV"


@pytest.mark.asyncio
async def test_promote_pending_approval_to_pending_does_not_publish_on_cas_miss():
    svc, repo, bus = _make_service()
    repo.activate_pending_approval_to_pending.return_value = None

    result = await svc.promote_pending_approval_to_pending(uuid4())

    assert result is None
    bus.publish.assert_not_called()


@pytest.mark.asyncio
async def test_promote_pending_approval_to_pending_propagates_repo_exception():
    svc, repo, bus = _make_service()
    repo.activate_pending_approval_to_pending.side_effect = RuntimeError("DB down")

    with pytest.raises(RuntimeError, match="DB down"):
        await svc.promote_pending_approval_to_pending(uuid4())
    bus.publish.assert_not_called()


# =============================================================================
# enter_closing
# =============================================================================


@pytest.mark.asyncio
async def test_enter_closing_publishes_when_status_observed_as_closing():
    svc, repo, bus = _make_service()
    trade_id = uuid4()
    row = {"id": str(trade_id), "status": "closing", "ticker": "MNQ"}
    repo.get_trade_by_id.return_value = row

    result = await svc.enter_closing(trade_id, exit_reason="operator_close")

    assert result is row
    repo.set_closing.assert_awaited_once_with(trade_id)
    repo.get_trade_by_id.assert_awaited_once_with(trade_id)
    name, event = bus.publish.await_args.args
    assert name == "TradeClosingEvent"
    assert event.trade is row
    assert event.reason == "operator_close"


@pytest.mark.asyncio
async def test_enter_closing_does_not_publish_when_row_missing():
    svc, repo, bus = _make_service()
    repo.get_trade_by_id.return_value = None

    result = await svc.enter_closing(uuid4(), exit_reason="eod")

    assert result is None
    bus.publish.assert_not_called()


@pytest.mark.asyncio
async def test_enter_closing_does_not_publish_when_status_not_closing():
    svc, repo, bus = _make_service()
    repo.get_trade_by_id.return_value = {"id": "x", "status": "open"}

    result = await svc.enter_closing(uuid4(), exit_reason="eod")

    assert result is not None
    bus.publish.assert_not_called()


# =============================================================================
# revert_closing
# =============================================================================


@pytest.mark.asyncio
async def test_revert_closing_publishes_when_row_observed_as_open():
    svc, repo, bus = _make_service()
    trade_id = uuid4()
    row = {"id": str(trade_id), "status": "open", "ticker": "MES"}
    repo.get_trade_by_id.return_value = row

    result = await svc.revert_closing(trade_id, reason="exit_send_failed")

    assert result is row
    repo.revert_closing.assert_awaited_once_with(trade_id)
    name, event = bus.publish.await_args.args
    assert name == "TradeClosingRevertedEvent"
    assert event.trade is row
    assert event.reason == "exit_send_failed"


@pytest.mark.asyncio
async def test_revert_closing_does_not_publish_when_still_closing():
    svc, repo, bus = _make_service()
    repo.get_trade_by_id.return_value = {"id": "x", "status": "closing"}

    await svc.revert_closing(uuid4())

    bus.publish.assert_not_called()


# =============================================================================
# cancel
# =============================================================================


@pytest.mark.asyncio
async def test_cancel_publishes_with_reason():
    svc, repo, bus = _make_service()
    trade_id = uuid4()
    row = {"id": str(trade_id), "status": "cancelled", "ticker": "MNQ"}
    repo.get_trade_by_id.return_value = row

    result = await svc.cancel(trade_id, reason="operator_cancel")

    assert result is row
    repo.cancel_trade.assert_awaited_once_with(trade_id, status="cancelled", closed_at=None)
    name, event = bus.publish.await_args.args
    assert name == "TradeCancelledEvent"
    assert event.reason == "operator_cancel"


@pytest.mark.asyncio
async def test_cancel_does_not_publish_when_status_mismatch():
    svc, repo, bus = _make_service()
    repo.get_trade_by_id.return_value = {"id": "x", "status": "open"}

    await svc.cancel(uuid4(), reason="bug_repro")

    bus.publish.assert_not_called()


@pytest.mark.asyncio
async def test_cancel_passes_closed_at_through_to_repo():
    svc, repo, bus = _make_service()
    ts = datetime(2026, 5, 12, 4, 0, tzinfo=timezone.utc)
    repo.get_trade_by_id.return_value = {"id": "x", "status": "cancelled"}

    await svc.cancel(uuid4(), reason="eod_expiration", closed_at=ts)

    repo.cancel_trade.assert_awaited_once_with(
        repo.cancel_trade.await_args.args[0], status="cancelled", closed_at=ts
    )
