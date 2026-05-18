"""Tests for the broker-aware create_limit_order_for_manual_trade flow.

Covers:
- Backtest mode is a no-op at the broker (no place_native_bracket call).
- Live mode without a resolved stop_loss.price raises and cancels the row
  rather than placing a broker order with an unbuildable bracket.
- Live mode where submit_bracket fails raises and the row ends cancelled
  (no Keryx-only zombie pending row).
- Live mode success places parents and re-fetches the row so the second
  TradePendingEvent carries bracket_state='awaiting_entry'.

Real DB via testcontainers, real BracketController + TradeRepository,
mock IBKRClient — the only true external boundary.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest

from schemas.system_config import SystemConfig
from schemas.trading_profiles import PositionSettings
from services.trading.trade_logger import disable_skip_mode, enable_skip_mode
from services.trading.trade_service import TradeService
from utils.transformers import safe_jsonb

_CONFIG = SystemConfig()


@pytest.fixture(autouse=True)
def _skip_trade_logs():
    enable_skip_mode()
    yield
    disable_skip_mode()


_DEFAULT_PROFILE_SETTINGS = json.dumps(
    {
        "position": {"ticker": "MES", "quantity": 1},
        "management": {
            "max_open_contracts_rth": 5,
            "exit_settings": {
                "stop_loss": {
                    "initial": 10.0,
                    "tighter": {"enabled": True, "stop_points": 5.0, "trigger_points": 15.0},
                },
                "take_profit": {
                    "min_level_distance_points": 20.0,
                    "key_level": {"enabled": False, "max_targets": 1, "distribution": [100]},
                    "remainder": {"enabled": True, "points": 40.0},
                },
            },
        },
        "qualification": {"alert_types": {}},
    }
)


@pytest.fixture(autouse=True)
async def _active_profile(db):
    # create_limit_order_for_manual_trade resolves from the active profile to
    # preserve risk-management config, so tests need a profile present.
    await db.execute(
        "INSERT INTO trading_profiles (name, settings, is_active, is_system) "
        "VALUES ('DEFAULT', $1::jsonb, TRUE, TRUE) "
        "ON CONFLICT (name) DO NOTHING",
        _DEFAULT_PROFILE_SETTINGS,
    )


@pytest.fixture
def mock_ibkr():
    ibkr = MagicMock()
    ibkr.is_connected = MagicMock(return_value=True)

    # Native-bracket placement: monotonic counter so each call gets fresh IDs.
    counter = {"n": 12345}

    async def _place_native_bracket(**kwargs):
        n = counter["n"]
        counter["n"] += 10
        return {
            "ok": True,
            "ibkr_entry_order_id": n,
            "ibkr_stop_order_id": n + 1,
            "ibkr_tp_order_id": n + 2,
            "error": None,
        }

    ibkr.place_native_bracket = AsyncMock(side_effect=_place_native_bracket)
    ibkr.modify_order = AsyncMock(return_value=True)
    ibkr.cancel_order = AsyncMock(return_value=True)
    ibkr.get_order_status = AsyncMock()
    ibkr.get_positions = AsyncMock(side_effect=RuntimeError("guard fails open"))
    ibkr.get_contract_ticker = MagicMock(return_value="MESM6")
    ibkr.place_market_order = AsyncMock(return_value=99999)
    ibkr.get_price = MagicMock(return_value=5995.0)
    return ibkr


def _alert_dict():
    return {
        "ticker": "MES",
        "direction": "long",
        "price": 6000.0,
        "source": "MANUAL",
    }


@pytest.mark.asyncio
async def test_backtest_skips_broker_placement(db, mock_ibkr):
    """backtest_run_id is not None → no place_native_bracket call, row stays pending."""
    service = TradeService(db, _CONFIG, ibkr_client=mock_ibkr)

    # Set up a backtest_runs row to satisfy the FK on trades.backtest_run_id.
    run_id = uuid4()
    await db.execute(
        """
        INSERT INTO backtest_runs (id, config_snapshot, date_range_start, date_range_end)
        VALUES ($1, '{}'::jsonb, NOW(), NOW())
        """,
        run_id,
    )

    config_svc = MagicMock()
    config_svc.get_position_settings = AsyncMock(
        return_value=PositionSettings(ticker="MES", quantity=1)
    )
    with (
        patch(
            "services.trading.trade_service.get_profile_config_service",
            return_value=config_svc,
        ),
        patch(
            "services.trading.trade_service.get_trading_account_label",
            return_value="Backtest",
        ),
        patch("services.trading.trade_service.get_event_bus") as mock_bus,
    ):
        mock_bus.return_value = AsyncMock()
        trade = await service.create_limit_order_for_manual_trade(
            alert_id=uuid4(),
            alert=_alert_dict(),
            limit_price=5995.0,
            account_name="Backtest",
            ticker="MES",
            price_stop_loss=5990.0,
            backtest_run_id=str(run_id),
            quantity_override=1,
        )

    mock_ibkr.place_native_bracket.assert_not_called()
    row = await db.fetchrow("SELECT status FROM keryx_trades WHERE id = $1", trade["id"])
    assert row["status"] == "pending"
    brackets = await db.fetch("SELECT 1 FROM keryx_brackets WHERE trade_id = $1", trade["id"])
    assert len(brackets) == 0


@pytest.mark.asyncio
async def test_live_missing_stop_raises_before_insert(db, mock_ibkr):
    """No resolved stop_loss.price in exit_settings → ValueError before insert.
    enforce_bracket_invariant runs pre-insert in live mode, so the row never
    even hits the DB. A fill on a row with no buildable bracket would land us
    in degraded or naked territory; reject at validation time."""
    service = TradeService(db, _CONFIG, ibkr_client=mock_ibkr)

    config_svc = MagicMock()
    config_svc.get_position_settings = AsyncMock(
        return_value=PositionSettings(ticker="MES", quantity=1)
    )

    bad_exit_settings = {"targets": [{"points": 10, "quantity": 1, "level": "manual"}]}

    with (
        patch(
            "services.trading.trade_service.get_profile_config_service",
            return_value=config_svc,
        ),
        patch(
            "services.trading.trade_service.get_trading_account_label",
            return_value="Paper",
        ),
        patch("services.trading.trade_service.get_event_bus") as mock_bus,
    ):
        mock_bus.return_value = AsyncMock()
        with pytest.raises(ValueError, match="stop"):
            await service.create_limit_order_for_manual_trade(
                alert_id=uuid4(),
                alert=_alert_dict(),
                limit_price=5995.0,
                ticker="MES",
                exit_settings_override=bad_exit_settings,
                quantity_override=1,
            )

    mock_ibkr.place_native_bracket.assert_not_called()
    rows = await db.fetch("SELECT status FROM keryx_trades WHERE ticker = 'MES'")
    assert len(rows) == 0


@pytest.mark.asyncio
async def test_live_submit_failure_raises_and_cancels_row(db, mock_ibkr):
    """submit_bracket fails (broker rejects parent) → RuntimeError + cancelled row.
    submit_bracket already marks the row cancelled internally; this verifies the
    higher-level surface (no zombie row, error surfaces to caller)."""
    mock_ibkr.place_native_bracket = AsyncMock(
        return_value={
            "ok": False,
            "ibkr_entry_order_id": None,
            "ibkr_stop_order_id": None,
            "ibkr_tp_order_id": None,
            "error": "rejected",
        }
    )
    service = TradeService(db, _CONFIG, ibkr_client=mock_ibkr)

    config_svc = MagicMock()
    config_svc.get_position_settings = AsyncMock(
        return_value=PositionSettings(ticker="MES", quantity=1)
    )

    with (
        patch(
            "services.trading.trade_service.get_profile_config_service",
            return_value=config_svc,
        ),
        patch(
            "services.trading.trade_service.get_trading_account_label",
            return_value="Paper",
        ),
        patch("services.trading.trade_service.get_event_bus") as mock_bus,
    ):
        mock_bus.return_value = AsyncMock()
        with pytest.raises(RuntimeError, match="Failed to place pending order"):
            await service.create_limit_order_for_manual_trade(
                alert_id=uuid4(),
                alert=_alert_dict(),
                limit_price=5995.0,
                ticker="MES",
                price_stop_loss=5990.0,
                quantity_override=1,
            )

    mock_ibkr.place_native_bracket.assert_awaited()
    # Post-migration 145: bracket_state was folded into trades.status. A
    # cancelled trade has status='cancelled'; the per-bracket sub-states
    # are now derived from keryx_orders + ibkr_orders.
    rows = await db.fetch("SELECT status FROM keryx_trades WHERE ticker = 'MES'")
    assert any(r["status"] == "cancelled" for r in rows)


@pytest.mark.asyncio
async def test_live_success_places_parent_and_publishes_second_event(db, mock_ibkr):
    """Happy path: parent placed, bracket row created with the entry orderId,
    two TradePendingEvent publishes (one before submit, one after the bracket
    is queued at IBKR).

    Post-migration 145 the per-bracket 'awaiting_entry' substate is derived
    from keryx_orders + broker truth, not stored on the trade row. The
    invariants we assert here are the observable ones: trade is pending, a
    bracket row exists, and the entry orderId on the bracket matches the
    mocked IBKR return.
    """
    service = TradeService(db, _CONFIG, ibkr_client=mock_ibkr)

    config_svc = MagicMock()
    config_svc.get_position_settings = AsyncMock(
        return_value=PositionSettings(ticker="MES", quantity=1)
    )

    with (
        patch(
            "services.trading.trade_service.get_profile_config_service",
            return_value=config_svc,
        ),
        patch(
            "services.trading.trade_service.get_trading_account_label",
            return_value="Paper",
        ),
        patch("services.trading.trade_service.get_event_bus") as mock_bus,
    ):
        bus_instance = AsyncMock()
        mock_bus.return_value = bus_instance
        trade = await service.create_limit_order_for_manual_trade(
            alert_id=uuid4(),
            alert=_alert_dict(),
            limit_price=5995.0,
            ticker="MES",
            price_stop_loss=5990.0,
            quantity_override=1,
        )

        # Two publishes: pre-submit (immediate UI feedback) and post-submit.
        assert bus_instance.publish.await_count == 2

    mock_ibkr.place_native_bracket.assert_awaited()
    row = await db.fetchrow(
        "SELECT status FROM keryx_trades WHERE id = $1",
        UUID(str(trade["id"])),
    )
    assert row["status"] == "pending"
    brackets = await db.fetch(
        """
        SELECT ko.ibkr_order_id AS ibkr_entry_order_id
        FROM keryx_brackets b
        JOIN keryx_orders ko ON ko.bracket_id = b.id AND ko.order_role = 'entry'
        WHERE b.trade_id = $1
        ORDER BY b.tp_rank
        """,
        UUID(str(trade["id"])),
    )
    assert len(brackets) == 1, "qty=1 trade → 1 bracket"
    assert brackets[0]["ibkr_entry_order_id"] == 12345


@pytest.mark.asyncio
async def test_manual_trade_preserves_profile_risk_mgmt_config(db, mock_ibkr):
    """When the operator supplies price_stop_loss / targets, the profile's
    tighter / stop_on_tp / time_based / atr_scale must survive into the
    trade's exit_settings — the override is on `price`, not the whole stop
    block. The seeded DEFAULT profile carries tighter.enabled=true."""
    service = TradeService(db, _CONFIG, ibkr_client=mock_ibkr)

    config_svc = MagicMock()
    config_svc.get_position_settings = AsyncMock(
        return_value=PositionSettings(ticker="MES", quantity=1)
    )

    with (
        patch(
            "services.trading.trade_service.get_profile_config_service",
            return_value=config_svc,
        ),
        patch(
            "services.trading.trade_service.get_trading_account_label",
            return_value="Paper",
        ),
        patch("services.trading.trade_service.get_event_bus") as mock_bus,
    ):
        mock_bus.return_value = AsyncMock()
        trade = await service.create_limit_order_for_manual_trade(
            alert_id=uuid4(),
            alert=_alert_dict(),
            limit_price=5995.0,
            ticker="MES",
            price_stop_loss=5990.0,
            quantity_override=1,
        )

    row = await db.fetchrow(
        "SELECT exit_settings FROM keryx_trades WHERE id = $1",
        UUID(str(trade["id"])),
    )
    exit_settings = safe_jsonb(row["exit_settings"]) or {}

    stop_loss = exit_settings.get("stop_loss") or {}
    assert stop_loss.get("price") == 5990.0, "operator price_stop_loss must win"
    tighter = stop_loss.get("tighter")
    assert tighter is not None, (
        "profile.stop_loss.tighter must merge into exit_settings.stop_loss "
        "when operator supplies price_stop_loss"
    )
    assert tighter.get("enabled") is True
    assert tighter.get("trigger_points") == 15.0
    assert tighter.get("stop_points") == 5.0
