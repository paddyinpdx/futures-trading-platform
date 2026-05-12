"""Unit tests for TradeStateService (Phase 1 of airtight plan).

Every public verb must pair the DB mutation with publication of the
corresponding event. INV-9 in test_bracket_invariants.py enforces this
structurally at the AST level; these tests pin the runtime behavior:

- Happy path: repo returns the mutated row → service publishes the event.
- CAS miss: repo returns None → service does NOT publish (no false event).
- Fetch-after-write verbs (enter_closing, revert_closing, cancel) only
  publish when the post-write row reflects the intended state.
- Exceptions from the repo propagate (the chokepoint is not a swallow point).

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
    repo.set_closing = AsyncMock()
    repo.revert_closing = AsyncMock()
    repo.cancel_trade = AsyncMock()
    repo.update_bracket_state_row = AsyncMock()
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
    row = {"id": str(trade_id), "status": "open", "bracket_state": "open", "ticker": "MNQ"}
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
# enter_closing
# =============================================================================


@pytest.mark.asyncio
async def test_enter_closing_publishes_when_status_observed_as_closing():
    svc, repo, bus = _make_service()
    trade_id = uuid4()
    initiated = datetime(2026, 5, 12, 3, 36, tzinfo=timezone.utc)
    row = {"id": str(trade_id), "status": "closing", "ticker": "MNQ"}
    repo.get_trade_by_id.return_value = row

    result = await svc.enter_closing(trade_id, initiated_at=initiated, exit_reason="operator_close")

    assert result is row
    repo.set_closing.assert_awaited_once_with(trade_id, initiated, "operator_close")
    repo.get_trade_by_id.assert_awaited_once_with(trade_id)
    name, event = bus.publish.await_args.args
    assert name == "TradeClosingEvent"
    assert event.trade is row
    assert event.reason == "operator_close"


@pytest.mark.asyncio
async def test_enter_closing_does_not_publish_when_row_missing():
    svc, repo, bus = _make_service()
    repo.get_trade_by_id.return_value = None

    result = await svc.enter_closing(
        uuid4(), initiated_at=datetime.now(timezone.utc), exit_reason="eod"
    )

    assert result is None
    bus.publish.assert_not_called()


@pytest.mark.asyncio
async def test_enter_closing_does_not_publish_when_status_not_closing():
    svc, repo, bus = _make_service()
    repo.get_trade_by_id.return_value = {"id": "x", "status": "open"}

    result = await svc.enter_closing(
        uuid4(), initiated_at=datetime.now(timezone.utc), exit_reason="eod"
    )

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
async def test_cancel_publishes_with_terminal_status_and_reason():
    svc, repo, bus = _make_service()
    trade_id = uuid4()
    row = {"id": str(trade_id), "status": "cancelled", "ticker": "MNQ"}
    repo.get_trade_by_id.return_value = row

    result = await svc.cancel(trade_id, terminal_status="cancelled", reason="operator_cancel")

    assert result is row
    repo.cancel_trade.assert_awaited_once_with(trade_id, status="cancelled", closed_at=None)
    name, event = bus.publish.await_args.args
    assert name == "TradeCancelledEvent"
    assert event.terminal_status == "cancelled"
    assert event.reason == "operator_cancel"


@pytest.mark.asyncio
async def test_cancel_does_not_publish_when_status_mismatch():
    svc, repo, bus = _make_service()
    repo.get_trade_by_id.return_value = {"id": "x", "status": "open"}

    await svc.cancel(uuid4(), terminal_status="cancelled", reason="bug_repro")

    bus.publish.assert_not_called()


@pytest.mark.asyncio
async def test_cancel_passes_closed_at_through_to_repo():
    svc, repo, bus = _make_service()
    ts = datetime(2026, 5, 12, 4, 0, tzinfo=timezone.utc)
    repo.get_trade_by_id.return_value = {"id": "x", "status": "expired"}

    await svc.cancel(uuid4(), terminal_status="expired", reason="eod_expiration", closed_at=ts)

    repo.cancel_trade.assert_awaited_once_with(
        repo.cancel_trade.await_args.args[0], status="expired", closed_at=ts
    )


# =============================================================================
# transition_bracket
# =============================================================================


@pytest.mark.asyncio
async def test_transition_bracket_publishes_with_previous_and_new_state():
    svc, repo, bus = _make_service()
    bracket_id = uuid4()
    row = {"id": str(bracket_id), "bracket_state": "closing"}
    repo.update_bracket_state_row.return_value = row

    result = await svc.transition_bracket(bracket_id, "closing", expected_state="open")

    assert result is row
    repo.update_bracket_state_row.assert_awaited_once_with(
        bracket_id, "closing", expected_state="open"
    )
    name, event = bus.publish.await_args.args
    assert name == "TradeBracketStateChangedEvent"
    assert event.bracket is row
    assert event.previous_state == "open"
    assert event.new_state == "closing"


@pytest.mark.asyncio
async def test_transition_bracket_does_not_publish_on_cas_miss():
    svc, repo, bus = _make_service()
    repo.update_bracket_state_row.return_value = None

    result = await svc.transition_bracket(uuid4(), "closed", expected_state="open")

    assert result is None
    bus.publish.assert_not_called()


@pytest.mark.asyncio
async def test_transition_bracket_carries_none_previous_state_when_no_cas():
    svc, repo, bus = _make_service()
    row = {"id": "x", "bracket_state": "modifying"}
    repo.update_bracket_state_row.return_value = row

    await svc.transition_bracket(uuid4(), "modifying")

    _, event = bus.publish.await_args.args
    assert event.previous_state is None
    assert event.new_state == "modifying"
