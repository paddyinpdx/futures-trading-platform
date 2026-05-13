"""TWS integration tests for TradeService position guards.

`_guard_open_against_ibkr_position` blocks new entries when IBKR holds an
opposite-direction position. `_guard_close_against_ibkr_position` blocks
closes when broker position is insufficient to cover the requested qty
(structural no-naked-overshoot enforcement; the 2026-05-08 incident
pattern).

Unit tests can mock `ibkr.get_positions()` but only a real TWS round-trip
proves the contract:
  - how IBKR reports a freshly-opened futures position (sign convention,
    quantity, ticker), and
  - that the guard reads that real state, not a stale cache.

Strategy: open a real opposite-direction helper position via direct
ib_async market order, wait for IBKR to acknowledge, then call the guard
and assert the boolean. tws_clean flattens before AND after each test.
"""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest
from ib_async import MarketOrder

from tests.tws._helpers import wait_for_portfolio_position
from tests.tws._probes import get_position_qty, wait_for_price

# Module-wide reruns for portfolio-cache flake: when TWS's account-data
# subscription is in a degraded state, `ibkr.get_positions()` returns 0
# despite fills landing. A rerun samples a fresh subscription window — it
# does NOT mask a real position-tracking regression.
pytestmark = [pytest.mark.asyncio, pytest.mark.flaky(reruns=1, reruns_delay=15)]


async def _open_helper_position(
    ibkr,
    ticker: str,
    action: str,
    qty: int,
    timeout: float = 30.0,
) -> int:
    """Place a MKT through the production-qualified contract and wait for IBKR
    to report the resulting net position. Returns the observed net qty.

    Two-stage wait: (1) `ib.positions()` reflects the fill (the position
    stream is subscribed by default on connect, fires within ~1s), then
    (2) `ibkr.get_positions()` reflects it (this reads `ib.portfolio()`,
    which is gated on the slower reqAccountUpdates stream). The guards
    under test read from the production `get_positions()` path; if we
    only wait on `ib.positions()`, the guard may run before portfolio
    sees the position and silently behave on a stale snapshot.
    """
    ib = ibkr._ib
    contract = ibkr._qualified_contracts.get(ticker)
    assert contract is not None, f"{ticker} not in _qualified_contracts — test wiring broken"
    ib.placeOrder(contract, MarketOrder(action, qty))

    is_buy = action == "BUY"
    expected = qty if is_buy else -qty
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        net = await get_position_qty(ibkr, ticker)
        if (is_buy and net >= qty) or (not is_buy and net <= -qty):
            break
        await asyncio.sleep(0.25)
    else:
        raise AssertionError(
            f"_open_helper_position: {action} {qty} {ticker} did not appear in "
            f"ib.positions() within {timeout}s (last seen={net})"
        )

    await wait_for_portfolio_position(ibkr, ticker, expected_qty=expected, timeout=timeout)
    return net


# =============================================================================
# Open guard
# =============================================================================


async def test_open_guard_blocks_against_opposite_ibkr_position(tws_harness, tws_clean):
    """A long entry attempt while IBKR holds a short must be refused.

    Without this guard, a +M open against an existing -N would silently
    arrive as net -N+M — the trader's "long M" lands as a smaller short.
    The guard MUST consult real broker state, so this test forces a real
    short position before invoking the guard.
    """
    ibkr = tws_harness.ibkr
    trade_service = tws_harness.trade_service
    assert trade_service is not None

    await wait_for_price(ibkr, "MNQ")

    net = await _open_helper_position(ibkr, "MNQ", "SELL", 1)
    assert net <= -1, f"helper short failed to land: got {net}"

    allowed = await trade_service._guard_open_against_ibkr_position(
        trade_id=uuid4(),
        ticker="MNQ",
        direction="long",
        quantity=2,
    )
    assert allowed is False, (
        f"Open guard let an opposite-direction open through despite IBKR "
        f"holding {net}. This would cause a naked offset."
    )


async def test_open_guard_allows_same_direction_extension(tws_harness, tws_clean):
    """Adding to an existing same-direction position is allowed.

    The guard only blocks OPPOSITE-direction opens. Position-extending is
    legitimate (averaging in, scaling up). This proves the guard
    isn't over-restrictive.
    """
    ibkr = tws_harness.ibkr
    trade_service = tws_harness.trade_service
    await wait_for_price(ibkr, "MNQ")

    net = await _open_helper_position(ibkr, "MNQ", "BUY", 1)
    assert net >= 1

    allowed = await trade_service._guard_open_against_ibkr_position(
        trade_id=uuid4(),
        ticker="MNQ",
        direction="long",
        quantity=1,
    )
    assert allowed is True, (
        f"Open guard rejected a same-direction extension; IBKR holds {net}. "
        f"Position-extending opens are legitimate."
    )


# =============================================================================
# Close guard
# =============================================================================


async def test_close_guard_blocks_when_position_insufficient(tws_harness, tws_clean):
    """Requesting a 5-contract close against an IBKR position of +1 must abort.

    Regression for 2026-05-08 incident: Keryx attempted SELL 2 to close
    after both bracket SLs had already filled, the legacy guard saw stale
    +2 cache, approved, and the SELL 2 landed on a flat book → naked -2
    short. The redesigned Stage-2 broker check refuses the close when
    available < requested.
    """
    ibkr = tws_harness.ibkr
    trade_service = tws_harness.trade_service
    await wait_for_price(ibkr, "MNQ")

    net = await _open_helper_position(ibkr, "MNQ", "BUY", 1)
    assert net >= 1

    allowed = await trade_service._guard_close_against_ibkr_position(
        trade_id=uuid4(),
        ticker="MNQ",
        direction="long",
        quantity=5,
        context="tws position-guard test",
    )
    assert allowed is False, (
        f"Close guard approved a close for 5 contracts against IBKR position "
        f"{net}. This is the 2026-05-08 over-sell pattern."
    )


async def test_close_guard_allows_when_position_sufficient(tws_harness, tws_clean):
    """When IBKR holds enough position in the right direction, close is allowed.

    Happy-path counterpart to the blocking case. Stage-1 (Keryx ledger)
    finds no unreflected fills for the fresh uuid; Stage-2 sees +2 ≥ 2;
    guard returns True.
    """
    ibkr = tws_harness.ibkr
    trade_service = tws_harness.trade_service
    await wait_for_price(ibkr, "MNQ")

    net = await _open_helper_position(ibkr, "MNQ", "BUY", 2)
    assert net >= 2

    allowed = await trade_service._guard_close_against_ibkr_position(
        trade_id=uuid4(),
        ticker="MNQ",
        direction="long",
        quantity=2,
        context="tws position-guard test",
    )
    assert allowed is True, (
        f"Close guard rejected a valid 2-contract close against IBKR position "
        f"{net}. This is the happy path; both stages should clear."
    )
