"""
Phase 1 / Bug 13.3 integration tests — phantom 'open' trades.

When a qualified trade alert reaches TradeService.create_market_order_for_trade_alert,
the trade row goes through `create_trade()` (status='pending') and then through
BracketController.submit_bracket(...) which is the placeholder that actually
talks to IBKR. The bug: `create_trade()` hardcoded status='open' in its INSERT
statement, so by the time `submit_bracket` ran the precondition check it saw
'open' and refused — leaving a Keryx trade row in status='open' with no IBKR
brackets behind it.

These tests go through the real public entry point
(`create_market_order_for_trade_alert`), use real repositories and a real
BracketController, and mock only IBKRClient at the external boundary. They
follow the Phase 4+ testing principles:

  - real entry point (the same method the qualifier subscriber calls in prod)
  - real internals (TradeService, BracketController, repositories, event bus)
  - mocks only at the external boundary (IBKRClient, price provider,
    profile config service — those are the seams between Keryx and the
    outside world or the live YAML/DB state we don't want under test here)

Today the success-path test fails because `submit_bracket` rejects the
hardcoded 'open' status; the failure-path test fails because the trade row
is left at status='open' with no brackets (the phantom). After Phase 1's
fixes (A1+A2+A3+A4) both pass.
"""

from datetime import datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest

from constants.market import PT_TZ
from repositories import Repositories
from schemas.trading_profiles import PositionSettings, ProfileSettings
from services.trading.trade_service import TradeService


# ---------------------------------------------------------------------------
# Profile / config fixtures (mock the YAML/DB layers, not the trading logic)
# ---------------------------------------------------------------------------


PROFILE_DICT = {
    "position": {"ticker": "MES", "quantity": 2},
    "qualification": {
        "gates": {},
        "alert_types": {"fvgrev": {"enabled": True}},
    },
    "management": {
        "exit_settings": {
            "stop_loss": {"initial": 10.0},
            "targets": [
                {"level": "fixed", "points": 10.0, "quantity": 1},
                {"level": "fixed", "points": 20.0, "quantity": 1},
            ],
        },
        "max_open_contracts_rth": 3,
        "last_entry_time_during_rth": "12:30",
    },
}

# Position quantity must equal the sum of target quantities (bracket
# invariant: N targets partition the N-contract position).
POSITION_CONFIG = PositionSettings(ticker="MES", quantity=2)

EXIT_SETTINGS_CONFIG = {
    "stop_loss": {"initial": 10.0},
    "targets": [
        {"level": "fixed", "points": 10.0, "quantity": 1},
        {"level": "fixed", "points": 20.0, "quantity": 1},
    ],
}


def _make_alert(direction: str = "bullish") -> dict[str, Any]:
    return {
        "ticker": "MES",
        "source": "FVGREV",
        "message": f"FVGREV {direction}",
        "direction": direction,
        "price": 6000.0,
        "icons": "",
        "metadata": {},
    }


def _make_profile_config_service():
    settings = ProfileSettings.model_validate(PROFILE_DICT)
    svc = MagicMock()
    svc.get_position_settings = AsyncMock(return_value=settings.position)
    svc.get_management_settings = AsyncMock(return_value=settings.management)
    svc.get_profile_settings = AsyncMock(return_value=settings)
    return svc


def _mock_ibkr_success() -> MagicMock:
    """IBKR with successful native-bracket placements (T1.1 path)."""
    ibkr = MagicMock()
    ibkr.is_connected = MagicMock(return_value=True)
    ibkr.get_contract_ticker = MagicMock(return_value="MESM6")
    ibkr.get_positions = AsyncMock(return_value=[])
    counter = {"n": 1000}

    async def _place(**kwargs: Any) -> dict[str, Any]:
        n = counter["n"]
        counter["n"] += 10
        return {
            "ok": True,
            "ibkr_entry_order_id": n,
            "ibkr_stop_order_id": n + 1,
            "ibkr_tp_order_id": n + 2,
            "error": None,
        }

    ibkr.place_native_bracket = AsyncMock(side_effect=_place)
    ibkr.modify_order = AsyncMock(return_value=True)
    ibkr.cancel_order = AsyncMock(return_value=True)
    ibkr.find_orders_by_ref = AsyncMock(return_value=[])
    ibkr.get_order_status = AsyncMock(return_value=None)
    return ibkr


def _mock_ibkr_place_failure() -> MagicMock:
    """IBKR where every place_native_bracket call returns ok=False (T1.2 path)."""
    ibkr = _mock_ibkr_success()

    async def _fail(**kwargs: Any) -> dict[str, Any]:
        return {
            "ok": False,
            "ibkr_entry_order_id": None,
            "ibkr_stop_order_id": None,
            "ibkr_tp_order_id": None,
            "error": "simulated broker rejection",
        }

    ibkr.place_native_bracket = AsyncMock(side_effect=_fail)
    return ibkr


def _make_service(db_pool, ibkr, system_config) -> TradeService:
    mock_price = AsyncMock()
    mock_price.get_price = AsyncMock(return_value=6000.0)
    service = TradeService(
        db_pool,
        system_config,
        price_provider=mock_price,
        ibkr_client=ibkr,
        ibkr_mode="paper",
    )
    service.repos = Repositories(db_pool)
    service.trade_repo = service.repos.trades
    return service


async def _insert_alert_and_qualification(
    db_pool, *, direction: str = "bullish"
) -> tuple[UUID, UUID]:
    """Seed a trade_alert + trade_alert_qualification row (FK targets).

    These two rows are upstream of the bug — the qualifier subscriber writes
    them before invoking create_market_order_for_trade_alert in prod. Going
    through the real qualification pipeline here would expand the test
    surface beyond the bug; instead we seed directly and pass the qual id
    into the entry point, matching what the qualifier subscriber does.
    """
    alert_id = uuid4()
    qual_id = uuid4()
    await db_pool.execute(
        """
        INSERT INTO trade_alerts (id, ticker, source, bias, tv_alert_message, price)
        VALUES ($1, 'MES', 'FVGREV', $2, $3, 6000.0)
        """,
        alert_id,
        direction,
        f"FVGREV {direction}",
    )
    await db_pool.execute(
        """
        INSERT INTO trade_alert_qualifications (id, trade_alert_id)
        VALUES ($1, $2)
        """,
        qual_id,
        alert_id,
    )
    return alert_id, qual_id


async def _cleanup(db_pool, alert_id: UUID, qual_id: UUID) -> None:
    await db_pool.execute(
        "DELETE FROM keryx_trades WHERE trade_alert_qualification_id = $1", qual_id
    )
    await db_pool.execute("DELETE FROM trade_alert_qualifications WHERE id = $1", qual_id)
    await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", alert_id)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestPhantomOpenTrades:
    """T1.1 / T1.2 — Bug 13.3 surfaces through the qualified-alert entry point."""

    @pytest.mark.asyncio
    async def test_qualified_alert_success_path_creates_pending_trade_with_brackets(
        self, db_pool, system_config
    ):
        """T1.1: a qualified FVGREV alert must produce a Keryx trade with the
        full N=2 bracket structure backing it.

        Before Bug 13.3 fix, this fails: `create_trade` returns a row at
        status='open', `submit_bracket` rejects the precondition, the call
        path raises ValueError, and the trade row is left as a phantom.

        After the fix, the trade is created at status='pending', brackets
        are placed, IBKR is called twice (one per slot), and the row is
        ready for the entry-fill callback to promote it to 'open'.
        """
        alert_id, qual_id = await _insert_alert_and_qualification(db_pool)
        try:
            ibkr = _mock_ibkr_success()
            service = _make_service(db_pool, ibkr, system_config)
            pcs = _make_profile_config_service()
            # 09:30 PT = mid-RTH so the overnight-cap branch is skipped.
            current_time = datetime(2026, 5, 14, 9, 30, tzinfo=PT_TZ)

            with (
                patch(
                    "services.trading.trade_service.get_profile_config_service",
                    return_value=pcs,
                ),
                patch("services.trading.trade_service.datetime") as mock_dt,
            ):
                mock_dt.now.return_value = current_time

                result = await service.create_market_order_for_trade_alert(
                    alert_id=alert_id,
                    alert=_make_alert(direction="bullish"),
                    trade_alert_qualification_id=qual_id,
                    account_name="TestPaper",
                    position_config=POSITION_CONFIG,
                    exit_settings_config=EXIT_SETTINGS_CONFIG,
                )

            assert result["action"] == "opened", f"Expected opened, got {result}"

            trades = await db_pool.fetch(
                "SELECT * FROM keryx_trades WHERE trade_alert_qualification_id = $1",
                qual_id,
            )
            assert len(trades) == 1
            trade = trades[0]
            # Status remains 'pending' until on_entry_fill promotes via the
            # entry fill callback — that's downstream of submit_bracket and
            # not exercised by this test.
            assert trade["status"] == "pending"

            brackets = await db_pool.fetch(
                """
                SELECT b.id, oe.ibkr_order_id AS ibkr_entry_order_id
                FROM keryx_brackets b
                LEFT JOIN keryx_orders oe
                  ON oe.bracket_id = b.id AND oe.order_role = 'entry'
                WHERE b.trade_id = $1
                """,
                trade["id"],
            )
            assert len(brackets) == 2
            assert all(b["ibkr_entry_order_id"] is not None for b in brackets)

            assert ibkr.place_native_bracket.await_count == 2
        finally:
            await _cleanup(db_pool, alert_id, qual_id)

    @pytest.mark.asyncio
    async def test_qualified_alert_broker_failure_does_not_leave_phantom_open_row(
        self, db_pool, system_config
    ):
        """T1.2: when every IBKR placement fails, the alert call must NOT leave
        a phantom 'open' Keryx trade behind.

        The visible failure mode of Bug 13.3 in prod (2026-05-14) was exactly
        this: 'open' rows with no broker brackets, surfaced to the UI as
        'Broker entry order failed' while the row sat in the dashboard.

        Today's behavior leaves the row at status='open' (because create_trade
        hardcoded 'open' and the cancel paths don't fire). The fix makes the
        row either never exist in 'open' (create_trade defaults to 'pending')
        or end up cancelled — but the phantom-open shape must be impossible.
        """
        alert_id, qual_id = await _insert_alert_and_qualification(db_pool)
        try:
            ibkr = _mock_ibkr_place_failure()
            service = _make_service(db_pool, ibkr, system_config)
            pcs = _make_profile_config_service()
            current_time = datetime(2026, 5, 14, 9, 30, tzinfo=PT_TZ)

            with (
                patch(
                    "services.trading.trade_service.get_profile_config_service",
                    return_value=pcs,
                ),
                patch("services.trading.trade_service.datetime") as mock_dt,
            ):
                mock_dt.now.return_value = current_time

                with pytest.raises(ValueError, match="Broker entry order failed"):
                    await service.create_market_order_for_trade_alert(
                        alert_id=alert_id,
                        alert=_make_alert(direction="bullish"),
                        trade_alert_qualification_id=qual_id,
                        account_name="TestPaper",
                        position_config=POSITION_CONFIG,
                        exit_settings_config=EXIT_SETTINGS_CONFIG,
                    )

            # The load-bearing assertion: no orphan 'open' row left behind.
            phantom = await db_pool.fetchrow(
                """
                SELECT t.id, t.status
                FROM keryx_trades t
                LEFT JOIN keryx_brackets b ON b.trade_id = t.id
                  AND EXISTS (
                      SELECT 1 FROM keryx_orders o
                      WHERE o.bracket_id = b.id
                        AND o.order_role = 'entry'
                        AND o.ibkr_order_id IS NOT NULL
                  )
                WHERE t.trade_alert_qualification_id = $1
                  AND t.status = 'open'
                  AND b.id IS NULL
                """,
                qual_id,
            )
            assert phantom is None, (
                f"Phantom 'open' trade row left behind: {dict(phantom) if phantom else None}"
            )

            # Stronger condition: every row associated with this qualification
            # must be in a terminal/cancelled state when broker placement
            # failed end-to-end.
            rows = await db_pool.fetch(
                "SELECT status FROM keryx_trades WHERE trade_alert_qualification_id = $1",
                qual_id,
            )
            for r in rows:
                assert r["status"] in ("cancelled", "closed"), (
                    f"Trade left in non-terminal status after broker failure: {r['status']}"
                )
        finally:
            await _cleanup(db_pool, alert_id, qual_id)
