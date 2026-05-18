"""TradeStateService — single chokepoint for state mutations + event publication.

Every mutation of trades.status MUST pair the DB write with publication of
the corresponding event. Today some state flips slip through unpaired:

- `BracketController._maybe_promote_trade_to_open` flips pending → open with no
  event (verified at bracket_controller.py; grep confirms TradeOpenedEvent
  is published only from `_create_trade`).
- `TradeService.close_trade` flips open → closing with no event (no Closing
  event existed historically, so the dashboard's "Closing…" badge never lit up).

Plus several silent cancel call sites. INV-9 (test_bracket_invariants.py)
enforces that every public verb in this module publishes; the structural
lift makes "forgot to publish" not a bug class anyone can introduce.

The per-bracket lifecycle is derived (see
services.trading.bracket_state_derivation). The trade-level state machine
has six status values (pending_approval, pending, open, closing, closed,
cancelled).

Phase 1 of this service was committed as a dormant skeleton; Phase 2
caller migrations remain pending.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Optional
from uuid import UUID

from events import (
    EventBus,
    TradeCancelledEvent,
    TradeClosingEvent,
    TradeClosingRevertedEvent,
    TradePendingEvent,
    TradePromotedToOpenEvent,
)

if TYPE_CHECKING:
    from domain.types import TradeRow
    from repositories.trades import TradeRepository


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class TradeStateService:
    """Mutation + publication chokepoint for trade state.

    Every public verb performs the DB write AND publishes the corresponding
    event in the same call. INV-9 enforces this structurally — adding a new
    verb without a `self._bus.publish(...)` call fails CI.
    """

    def __init__(self, repo: "TradeRepository", bus: EventBus) -> None:
        self._repo = repo
        self._bus = bus

    async def promote_pending_approval_to_pending(
        self, trade_id: UUID, *, alert_source: Optional[str] = None
    ) -> "Optional[TradeRow]":
        """Atomic operator-approval transition: pending_approval → pending.

        Wraps `TradeRepository.activate_pending_approval_to_pending`, which
        CAS's status from 'pending_approval' to 'pending' and returns the
        updated row, or None on CAS miss.

        Publishes `TradePendingEvent` on success — from a UI perspective the
        post-approval trade is identical to any other pending LMT, so the
        existing pending fan-out (WebSocket card swap, TTS) covers it.
        """
        row = await self._repo.activate_pending_approval_to_pending(trade_id)
        if row is None:
            return None
        await self._bus.publish(
            "TradePendingEvent",
            TradePendingEvent(trade=row, timestamp=_utcnow(), alert_source=alert_source),
        )
        return row

    async def promote_pending_to_open(
        self, trade_id: UUID, *, alert_source: Optional[str] = None
    ) -> "Optional[TradeRow]":
        """Atomic pending → open transition.

        Wraps `TradeRepository.activate_pending_to_open`, which CAS's
        status from 'pending' to 'open' and returns the updated row, or
        None on CAS miss. The awaiting_entry → open substep is derived from
        keryx_orders / ibkr_orders.

        Publishes `TradePromotedToOpenEvent` on success.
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
        exit_reason: str,
    ) -> "Optional[TradeRow]":
        """Transition open → closing.

        Wraps `TradeRepository.set_closing`. The "when did closing start"
        timestamp lives on the keryx_orders exit-leg row (`pending_since`);
        the close-trigger reason lives on the persistent `exit_reason`
        column. Callers insert that row via the KeryxOrdersRepository in
        the same transaction.

        Publishes `TradeClosingEvent` when the row is observed in
        'closing' state.
        """
        await self._repo.set_closing(trade_id)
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
        reason: str,
        closed_at: Optional[datetime] = None,
    ) -> "Optional[TradeRow]":
        """Cancel a pending trade.

        Wraps `TradeRepository.cancel_trade(trade_id, status='cancelled', closed_at)`.
        The status enum has only 'cancelled' as the terminal-for-pending
        value; substate distinctions are carried by `reason`.

        Publishes `TradeCancelledEvent` so the dashboard removes the
        position card and TTS announces.
        """
        await self._repo.cancel_trade(trade_id, status="cancelled", closed_at=closed_at)
        row = await self._repo.get_trade_by_id(trade_id)
        if row is None or row.get("status") != "cancelled":
            return row
        await self._bus.publish(
            "TradeCancelledEvent",
            TradeCancelledEvent(
                trade=row,
                reason=reason,
                timestamp=_utcnow(),
            ),
        )
        return row
