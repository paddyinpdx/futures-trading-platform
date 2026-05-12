"""TradeStateService — single chokepoint for state mutations + event publication.

Per plans/ibkr-airtight-structural-fix.md §4, every mutation of trades.status
or trade_brackets.bracket_state MUST pair the DB write with publication of the
corresponding event. Today two state flips slip through unpaired:

- `BracketController._maybe_promote_trade_to_open` flips pending → open with no
  event (verified at bracket_controller.py:472; grep confirms TradeOpenedEvent
  is published only from `_create_trade`).
- `TradeService.close_trade` flips open → closing with no event (no Closing
  event exists today, so the dashboard's "Closing…" badge never lights up).

Plus eight silent cancel call sites and ~10 silent `update_bracket_state*`
sites. INV-9 (test_bracket_invariants.py) enforces that every public verb in
this module publishes; the structural lift makes "forgot to publish" not a
bug class anyone can introduce.

Phase 1 (this file): dormant skeleton. The service exists, the events fire,
the AST invariant pins the pairing — but no caller is migrated. Each Phase 2
migration step routes one caller through this chokepoint and is independently
deployable.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Optional
from uuid import UUID

from events import (
    EventBus,
    TradeBracketStateChangedEvent,
    TradeCancelledEvent,
    TradeClosingEvent,
    TradeClosingRevertedEvent,
    TradePromotedToOpenEvent,
)

if TYPE_CHECKING:
    from domain.types import BracketRow, TradeRow
    from repositories.trades import TradeRepository


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class TradeStateService:
    """Mutation + publication chokepoint for trade and bracket state.

    Every public verb performs the DB write AND publishes the corresponding
    event in the same call. INV-9 enforces this structurally — adding a new
    verb without a `self._bus.publish(...)` call fails CI.
    """

    def __init__(self, repo: "TradeRepository", bus: EventBus) -> None:
        self._repo = repo
        self._bus = bus

    async def promote_pending_to_open(
        self, trade_id: UUID, *, alert_source: Optional[str] = None
    ) -> "Optional[TradeRow]":
        """Atomic pending → open transition.

        Wraps `TradeRepository.activate_pending_to_open`, which CAS's
        bracket_state from 'awaiting_entry' to 'open' (and status from
        'pending' to 'open' in the same UPDATE for LMT rows) and returns
        the updated row, or None on CAS miss.

        Publishes `TradePromotedToOpenEvent` on success. This is the event
        that drives TTS + WebSocket on LMT entry-bracket fill — today the
        promotion is silent (bracket_controller.py:472).
        """
        row = await self._repo.activate_pending_to_open(trade_id)
        if row is None:
            return None
        await self._bus.publish(
            "TradePromotedToOpenEvent",
            TradePromotedToOpenEvent(trade=row, timestamp=_utcnow(), alert_source=alert_source),
        )
        return row

    async def enter_closing(
        self,
        trade_id: UUID,
        *,
        initiated_at: datetime,
        exit_reason: str,
    ) -> "Optional[TradeRow]":
        """Transition open → closing.

        Wraps `TradeRepository.set_closing` (status='closing',
        ibkr_closing_initiated_at, ibkr_pending_exit_reason). Today this
        repo method returns None; we fetch the row after the write so the
        event payload carries the full mutated trade.

        Publishes `TradeClosingEvent` when the row is observed in 'closing'
        state. The dashboard subscribes to drive the "Closing…" badge.
        """
        await self._repo.set_closing(trade_id, initiated_at, exit_reason)
        row = await self._repo.get_trade_by_id(trade_id)
        if row is None or row.get("status") != "closing":
            return row
        await self._bus.publish(
            "TradeClosingEvent",
            TradeClosingEvent(trade=row, reason=exit_reason, timestamp=_utcnow()),
        )
        return row

    async def revert_closing(
        self, trade_id: UUID, *, reason: Optional[str] = None
    ) -> "Optional[TradeRow]":
        """Transition closing → open (exit order failed / aborted).

        Wraps `TradeRepository.revert_closing`. The repo's WHERE clause
        guards on `status = 'closing'`, so this is a no-op for trades that
        moved past that state. The post-write fetch tells us whether the
        revert actually fired (status now 'open'); we only publish if so.

        Publishes `TradeClosingRevertedEvent` so the dashboard clears the
        "Closing…" badge.
        """
        await self._repo.revert_closing(trade_id)
        row = await self._repo.get_trade_by_id(trade_id)
        if row is None or row.get("status") != "open":
            return row
        await self._bus.publish(
            "TradeClosingRevertedEvent",
            TradeClosingRevertedEvent(trade=row, timestamp=_utcnow(), reason=reason),
        )
        return row

    async def cancel(
        self,
        trade_id: UUID,
        *,
        terminal_status: str,
        reason: str,
        closed_at: Optional[datetime] = None,
    ) -> "Optional[TradeRow]":
        """Cancel a pending trade.

        Wraps `TradeRepository.cancel_trade(trade_id, status, closed_at)`.
        `terminal_status` must be one of 'cancelled', 'expired',
        'invalidated' (the three values the repo accepts today).

        Publishes `TradeCancelledEvent` so the dashboard removes the
        position card and TTS announces. Today this transition is silent
        at 8 call sites (see plans/ibkr-airtight-structural-fix.md §2
        finding D).
        """
        await self._repo.cancel_trade(trade_id, status=terminal_status, closed_at=closed_at)
        row = await self._repo.get_trade_by_id(trade_id)
        if row is None or row.get("status") != terminal_status:
            return row
        await self._bus.publish(
            "TradeCancelledEvent",
            TradeCancelledEvent(
                trade=row,
                terminal_status=terminal_status,
                reason=reason,
                timestamp=_utcnow(),
            ),
        )
        return row

    async def transition_bracket(
        self,
        bracket_id: UUID,
        new_state: str,
        *,
        expected_state: Optional[str] = None,
    ) -> "Optional[BracketRow]":
        """Transition a single trade_brackets row's bracket_state.

        Wraps `TradeRepository.update_bracket_state_row`. When
        `expected_state` is provided the repo uses CAS — `None` is returned
        if another writer already moved the row.

        Publishes `TradeBracketStateChangedEvent` on success. The payload
        carries the previous_state from the caller (or None when the caller
        bypassed CAS), letting subscribers reason about the transition
        without an extra fetch.
        """
        row = await self._repo.update_bracket_state_row(
            bracket_id, new_state, expected_state=expected_state
        )
        if row is None:
            return None
        await self._bus.publish(
            "TradeBracketStateChangedEvent",
            TradeBracketStateChangedEvent(
                bracket=row,
                new_state=new_state,
                previous_state=expected_state,
                timestamp=_utcnow(),
            ),
        )
        return row
