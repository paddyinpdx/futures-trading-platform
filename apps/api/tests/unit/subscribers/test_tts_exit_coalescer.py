"""TTS paired-exit coalescer (Chunk 6).

The coalescer buffers per-trade TradePartialCloseEvents and either flushes
them as one trade-close announcement (when TradeClosedEvent arrives) or
speaks them individually after the timeout.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import cast
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from domain.types import TradeRow
from events import TradeClosedEvent, TradePartialCloseEvent
from subscribers.price_subscriber import (
    TradeClosedSubscriber,
    TradePartialCloseSubscriber,
    TtsExitCoalescer,
    _aggregate_close_exit_reason,
    reset_tts_exit_coalescer,
)


@pytest.fixture(autouse=True)
def _reset_coalescer_between_tests():
    reset_tts_exit_coalescer()
    yield
    reset_tts_exit_coalescer()


def _make_partial(
    trade_id: str,
    *,
    quantity: int = 1,
    remaining: int = 0,
    reason: str = "stop_loss",
    price: float = 6040.0,
    pnl_points: float = -10.0,
    pnl_dollars: float = -50.0,
) -> TradePartialCloseEvent:
    return TradePartialCloseEvent(
        trade_id=trade_id,
        ticker="MES",
        direction="long",
        quantity=quantity,
        remaining_quantity=remaining,
        exit_price=price,
        exit_reason=reason,
        pnl_points=pnl_points,
        pnl_dollars=pnl_dollars,
        timestamp=datetime.now(timezone.utc),
        time_context=None,
    )


def _make_closed(trade_id: str, *, exit_reason: str = "unknown") -> TradeClosedEvent:
    trade = cast(
        TradeRow,
        {
            "id": trade_id,
            "ticker": "MES",
            "contract_ticker": "MESM6",
            "direction": "long",
            "entry_price": 6050.0,
            "exit_price": 6040.0,
            "exit_reason": exit_reason,
            "pnl_points": -10.0,
        },
    )
    return TradeClosedEvent(
        trade=trade,
        exit_reason=exit_reason,
        timestamp=datetime.now(timezone.utc),
        time_context=None,
    )


class TestAggregateCloseExitReason:
    @pytest.mark.asyncio
    async def test_all_partials_share_reason_returns_it(self):
        trade_id = str(uuid4())
        c = TtsExitCoalescer(timeout_seconds=10)
        c.add_partial(_make_partial(trade_id, reason="stop_loss"))
        c.add_partial(_make_partial(trade_id, reason="stop_loss"))
        bundle = c.consume_for_close(trade_id)
        assert _aggregate_close_exit_reason(bundle, fallback="unknown") == "stop_loss"

    @pytest.mark.asyncio
    async def test_divergent_partials_returns_fallback(self):
        trade_id = str(uuid4())
        c = TtsExitCoalescer(timeout_seconds=10)
        c.add_partial(_make_partial(trade_id, reason="tp:D8EMA"))
        c.add_partial(_make_partial(trade_id, reason="stop_loss"))
        bundle = c.consume_for_close(trade_id)
        assert _aggregate_close_exit_reason(bundle, fallback="manual") == "manual"

    def test_no_bundle_returns_fallback(self):
        assert _aggregate_close_exit_reason(None, fallback="eod_close") == "eod_close"


class TestCoalesceOnTradeClosedEvent:
    @pytest.mark.asyncio
    async def test_paired_sl_coalesces_to_one_announcement(self):
        """Both brackets stop out → 2 partials + closed → ONE TTS announcement."""
        trade_id = str(uuid4())
        with (
            patch("subscribers.price_subscriber.tts_enabled", new=AsyncMock(return_value=True)),
            patch("subscribers.price_subscriber.announce") as mock_announce,
            patch(
                "subscribers.price_subscriber.send_to_frontend",
                new=AsyncMock(),
            ),
            patch(
                "subscribers.price_subscriber.should_suppress_broadcast",
                return_value=True,
            ),
            patch("subscribers.price_subscriber.send_push", new=AsyncMock()),
        ):
            partial_sub = TradePartialCloseSubscriber()
            closed_sub = TradeClosedSubscriber()
            await partial_sub.handle(_make_partial(trade_id, reason="stop_loss"))
            await partial_sub.handle(_make_partial(trade_id, reason="stop_loss"))
            await closed_sub.handle(_make_closed(trade_id, exit_reason="unknown"))

            assert mock_announce.call_count == 1
            spoken = mock_announce.call_args.args[0]
            # Aggregated reason wins over the close event's "unknown".
            assert "stop loss" in spoken.lower()

    @pytest.mark.asyncio
    async def test_paired_tp_coalesces_to_one_announcement(self):
        trade_id = str(uuid4())
        with (
            patch("subscribers.price_subscriber.tts_enabled", new=AsyncMock(return_value=True)),
            patch("subscribers.price_subscriber.announce") as mock_announce,
            patch(
                "subscribers.price_subscriber.send_to_frontend",
                new=AsyncMock(),
            ),
            patch(
                "subscribers.price_subscriber.should_suppress_broadcast",
                return_value=True,
            ),
            patch("subscribers.price_subscriber.send_push", new=AsyncMock()),
        ):
            partial_sub = TradePartialCloseSubscriber()
            closed_sub = TradeClosedSubscriber()
            await partial_sub.handle(_make_partial(trade_id, reason="tp:D8EMA"))
            await partial_sub.handle(_make_partial(trade_id, reason="tp:D8EMA"))
            await closed_sub.handle(_make_closed(trade_id, exit_reason="unknown"))

            assert mock_announce.call_count == 1
            spoken = mock_announce.call_args.args[0]
            # "tp:D8EMA" passes through format_trade_close_for_tts's
            # "take profit" fallback for unmapped tp:* labels.
            assert "take profit" in spoken.lower()


class TestTimeoutSpeaksPartials:
    @pytest.mark.asyncio
    async def test_solo_partial_speaks_after_timeout(self):
        """One partial arrives, no closed event within window → speak it solo."""
        trade_id = str(uuid4())
        with (
            patch("subscribers.price_subscriber.tts_enabled", new=AsyncMock(return_value=True)),
            patch("subscribers.price_subscriber.announce") as mock_announce,
            patch(
                "subscribers.price_subscriber.send_to_frontend",
                new=AsyncMock(),
            ),
            patch(
                "subscribers.price_subscriber.should_suppress_broadcast",
                return_value=True,
            ),
            patch("subscribers.price_subscriber.send_push", new=AsyncMock()),
            patch(
                "subscribers.price_subscriber._tts_exit_coalescer",
                TtsExitCoalescer(timeout_seconds=0.05),
            ),
        ):
            partial_sub = TradePartialCloseSubscriber()
            await partial_sub.handle(
                _make_partial(trade_id, quantity=1, remaining=1, reason="tp:tp1")
            )
            await asyncio.sleep(0.2)
            assert mock_announce.call_count == 1
            spoken = mock_announce.call_args.args[0]
            assert "1 contracts" in spoken or "MES" in spoken

    @pytest.mark.asyncio
    async def test_terminal_partial_never_speaks_solo(self):
        """A remaining=0 partial that buffers after its TradeClosedEvent
        already spoke (the live SL/TP fill ordering) must NOT be re-spoken
        on timeout — the close summary already covered it. Reproduces the
        noisy duplicate "Closed N contracts … 0 remaining" report."""
        trade_id = str(uuid4())
        with (
            patch("subscribers.price_subscriber.tts_enabled", new=AsyncMock(return_value=True)),
            patch("subscribers.price_subscriber.announce") as mock_announce,
            patch(
                "subscribers.price_subscriber.send_to_frontend",
                new=AsyncMock(),
            ),
            patch(
                "subscribers.price_subscriber.should_suppress_broadcast",
                return_value=True,
            ),
            patch("subscribers.price_subscriber.send_push", new=AsyncMock()),
            patch(
                "subscribers.price_subscriber._tts_exit_coalescer",
                TtsExitCoalescer(timeout_seconds=0.05),
            ),
        ):
            closed_sub = TradeClosedSubscriber()
            partial_sub = TradePartialCloseSubscriber()
            # Live ordering: finalize publishes the close first…
            await closed_sub.handle(_make_closed(trade_id, exit_reason="stop_loss"))
            # …then the terminal (remaining=0) partial buffers behind it.
            await partial_sub.handle(
                _make_partial(trade_id, quantity=1, remaining=0, reason="stop_loss")
            )
            await asyncio.sleep(0.2)
            # Only the close summary spoke; the terminal partial stayed silent.
            assert mock_announce.call_count == 1
            spoken = mock_announce.call_args.args[0]
            assert "remaining" not in spoken.lower()


class TestNoBundleNoConsumeSpeaksClose:
    @pytest.mark.asyncio
    async def test_close_without_preceding_partial_speaks_one_announcement(self):
        """Path-3 EOD close with no partials buffered → speak the close
        announcement using the close event's own exit_reason."""
        trade_id = str(uuid4())
        with (
            patch("subscribers.price_subscriber.tts_enabled", new=AsyncMock(return_value=True)),
            patch("subscribers.price_subscriber.announce") as mock_announce,
            patch(
                "subscribers.price_subscriber.send_to_frontend",
                new=AsyncMock(),
            ),
            patch(
                "subscribers.price_subscriber.should_suppress_broadcast",
                return_value=True,
            ),
            patch("subscribers.price_subscriber.send_push", new=AsyncMock()),
        ):
            closed_sub = TradeClosedSubscriber()
            await closed_sub.handle(_make_closed(trade_id, exit_reason="eod_close"))
            assert mock_announce.call_count == 1
