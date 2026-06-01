"""Integration tests for cross-family direction-change closure.

Proves end-to-end (real DB + real TradeService) that
`exit_settings.close_opposite_dir_trades_before_opening` actually closes
opposing-direction trades across trade-opening families when a new trade
opens via `_create_trade`:

  - HTFMR trigger (source LRCTAG/HTFPVTSWP, metadata.htfmr) closes an
    opposing FVGREV trade → exit_reason 'htfmr_direction_change'.
  - FVGREV alert closes an opposing HTFMR trade → exit_reason
    'fvgrev_direction_change'.

Each direction has an OFF control proving the legacy same-family scope
leaves the opposing trade open. The unit tests in
`tests/unit/services/trading/test_dir_change_filter.py` cover the pure
resolver; these tests cover the wiring the resolver feeds:
`_create_trade` reading the toggle off `exit_settings_config`,
`_close_opposing_trades` honoring the source filter against real rows, and
the exit_reason landing in `trade_exits`.

Only mock: price_provider (no live feed) and ProfileConfigService (the
toggle is read off exit_settings_config, but `_create_trade` still calls
get_profile_config_service for the CB/overnight branches — a no-DLL
profile + RTH time keep those no-ops).
"""

from datetime import datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest

from constants.market import PT_TZ
from context import TimeContext
from repositories import Repositories
from schemas.trading_profiles import PositionSettings, ProfileSettings
from services.trading.trade_service import TradeService

PT = PT_TZ

# No daily_loss_limit → the CB re-check after direction_change is skipped,
# isolating these tests to the closure behavior itself.
PROFILE = {
    "position": {"ticker": "MES", "quantity": 1},
    "qualification": {"gates": {}, "alert_types": {"fvgrev": {"enabled": True}}},
    "htfmr": {"enabled": True},
    "management": {
        "exit_settings": {"stop_loss": {"initial": 10.0}},
        "max_open_contracts_rth": 3,
        "last_entry_time_during_rth": "12:30",
    },
}

POSITION_CONFIG = PositionSettings(ticker="MES", quantity=1)
# 09:00 PT = mid-RTH, so the overnight-cap clamp branch is skipped.
RTH_TIME = datetime(2026, 2, 4, 9, 0, tzinfo=PT)


def _exit_config(*, close_opposite: bool) -> dict:
    return {
        "stop_loss": {"initial": 10.0},
        "close_opposite_dir_trades_before_opening": close_opposite,
    }


def _make_service(db_pool, system_config):
    mock_price = AsyncMock()
    mock_price.get_price = AsyncMock(return_value=6000.0)
    repos = Repositories(db_pool)
    service = TradeService(db_pool, system_config, price_provider=mock_price)
    service.repos = repos
    service.trade_repo = repos.trades
    return service


def _make_pcs():
    settings = ProfileSettings.model_validate(PROFILE)
    svc = MagicMock()
    svc.get_management_settings = AsyncMock(return_value=settings.management)
    svc.get_profile_settings = AsyncMock(return_value=settings)
    return svc


def _make_alert(source: str, direction: str, *, htfmr: bool) -> dict:
    return {
        "ticker": "MES",
        "source": source,
        "message": f"{source} {direction}",
        "direction": direction,
        "price": 6000.0,
        "icons": "",
        # The resolver keys on `metadata.htfmr is not None`. HTFMR triggers
        # carry it; FVGREV alerts carry an empty dict (no htfmr key).
        "metadata": {"htfmr": {"origin_source": source}} if htfmr else {},
    }


async def _insert_backtest_run(db_pool, run_id) -> None:
    await db_pool.execute(
        """
        INSERT INTO backtest_runs (id, config_snapshot, date_range_start, date_range_end)
        VALUES ($1, '{}'::jsonb, $2, $2)
        """,
        run_id,
        datetime(2026, 2, 4).date(),
    )


async def _insert_open_trade(db_pool, *, direction: str, alert_source: str, bt_run_id) -> UUID:
    """Insert an open trade whose alert_source is visible via the qualification JOIN."""
    alert_id = uuid4()
    qual_id = uuid4()
    trade_id = uuid4()
    await db_pool.execute(
        """
        INSERT INTO trade_alerts (id, ticker, source, bias, tv_alert_message, price)
        VALUES ($1, 'MES', $2, $3, $4, 6000.0)
        """,
        alert_id,
        alert_source,
        "bullish" if direction == "long" else "bearish",
        f"{alert_source} {direction}",
    )
    await db_pool.execute(
        """
        INSERT INTO trade_alert_qualifications (id, trade_alert_id, backtest_run_id)
        VALUES ($1, $2, $3)
        """,
        qual_id,
        alert_id,
        bt_run_id,
    )
    await db_pool.execute(
        """
        INSERT INTO keryx_trades (
            id, ticker, direction, entry_price, trading_account, status,
            opened_at, backtest_run_id, exit_settings, trade_alert_qualification_id
        ) VALUES ($1, 'MES', $2, $3, 'Backtest', 'open', $4, $5, $6, $7)
        """,
        trade_id,
        direction,
        Decimal("6000.0"),
        datetime(2026, 2, 4, 7, 30, tzinfo=PT),
        bt_run_id,
        '{"stop_loss": {"price": 5900}}',
        qual_id,
    )
    return trade_id


async def _latest_exit_reason(db_pool, trade_id: UUID) -> str | None:
    row = await db_pool.fetchrow(
        """
        SELECT exit_reason FROM trade_exits
        WHERE trade_id = $1 ORDER BY exit_sequence DESC LIMIT 1
        """,
        trade_id,
    )
    return str(row["exit_reason"]) if row else None


async def _status(db_pool, trade_id: UUID) -> str:
    row = await db_pool.fetchrow("SELECT status FROM keryx_trades WHERE id = $1", trade_id)
    return str(row["status"])


async def _cleanup(db_pool, bt_run_id) -> None:
    """Delete everything scoped to this run (exits → trades → quals → alerts → run)."""
    await db_pool.execute(
        """
        DELETE FROM trade_exits WHERE trade_id IN (
            SELECT id FROM keryx_trades WHERE backtest_run_id = $1
        )
        """,
        bt_run_id,
    )
    alert_ids = [
        r["trade_alert_id"]
        for r in await db_pool.fetch(
            "SELECT trade_alert_id FROM trade_alert_qualifications WHERE backtest_run_id = $1",
            bt_run_id,
        )
    ]
    await db_pool.execute("DELETE FROM keryx_trades WHERE backtest_run_id = $1", bt_run_id)
    await db_pool.execute(
        "DELETE FROM trade_alert_qualifications WHERE backtest_run_id = $1", bt_run_id
    )
    for aid in alert_ids:
        await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", aid)
    await db_pool.execute("DELETE FROM backtest_runs WHERE id = $1", bt_run_id)


async def _open_via_create_trade(service, *, alert, bt_run_id, close_opposite):
    with patch(
        "services.trading.trade_service.get_profile_config_service",
        return_value=_make_pcs(),
    ):
        return await service._create_trade(
            alert_id=uuid4(),
            alert=alert,
            time_context=TimeContext(ticker="MES", current_time=RTH_TIME),
            backtest_run_id=str(bt_run_id),
            account_name="Backtest",
            ticker="MES",
            position_config=POSITION_CONFIG,
            exit_settings_config=_exit_config(close_opposite=close_opposite),
        )


class TestHTFMRClosesOpposingFVGREV:
    """The previously-unproven direction: an HTFMR trigger closes an
    opposing-direction FVGREV trade."""

    @pytest.mark.asyncio
    async def test_htfmr_closes_opposing_fvgrev_when_on(self, db_pool, system_config):
        bt_run_id = uuid4()
        try:
            await _insert_backtest_run(db_pool, bt_run_id)
            fvgrev_long = await _insert_open_trade(
                db_pool, direction="long", alert_source="FVGREV", bt_run_id=bt_run_id
            )
            service = _make_service(db_pool, system_config)

            # Bearish HTFMR trigger (HTFPVTSWP) → opposite of the long.
            new_trade = await _open_via_create_trade(
                service,
                alert=_make_alert("HTFPVTSWP", "bearish", htfmr=True),
                bt_run_id=bt_run_id,
                close_opposite=True,
            )

            assert new_trade is not None
            assert await _status(db_pool, fvgrev_long) == "closed"
            assert await _latest_exit_reason(db_pool, fvgrev_long) == "htfmr_direction_change"
        finally:
            await _cleanup(db_pool, bt_run_id)

    @pytest.mark.asyncio
    async def test_htfmr_leaves_fvgrev_open_when_off(self, db_pool, system_config):
        """Toggle OFF → legacy same-family scope: HTFMR closes only HTFMR,
        so the opposing FVGREV trade stays open."""
        bt_run_id = uuid4()
        try:
            await _insert_backtest_run(db_pool, bt_run_id)
            fvgrev_long = await _insert_open_trade(
                db_pool, direction="long", alert_source="FVGREV", bt_run_id=bt_run_id
            )
            service = _make_service(db_pool, system_config)

            new_trade = await _open_via_create_trade(
                service,
                alert=_make_alert("HTFPVTSWP", "bearish", htfmr=True),
                bt_run_id=bt_run_id,
                close_opposite=False,
            )

            assert new_trade is not None
            assert await _status(db_pool, fvgrev_long) == "open"
            assert await _latest_exit_reason(db_pool, fvgrev_long) is None
        finally:
            await _cleanup(db_pool, bt_run_id)


class TestFVGREVClosesOpposingHTFMR:
    """The BT-observed direction, locked at the integration layer: an FVGREV
    alert closes an opposing-direction HTFMR trade."""

    @pytest.mark.asyncio
    async def test_fvgrev_closes_opposing_htfmr_when_on(self, db_pool, system_config):
        bt_run_id = uuid4()
        try:
            await _insert_backtest_run(db_pool, bt_run_id)
            htfmr_long = await _insert_open_trade(
                db_pool, direction="long", alert_source="HTFPVTSWP", bt_run_id=bt_run_id
            )
            service = _make_service(db_pool, system_config)

            new_trade = await _open_via_create_trade(
                service,
                alert=_make_alert("FVGREV", "bearish", htfmr=False),
                bt_run_id=bt_run_id,
                close_opposite=True,
            )

            assert new_trade is not None
            assert await _status(db_pool, htfmr_long) == "closed"
            assert await _latest_exit_reason(db_pool, htfmr_long) == "fvgrev_direction_change"
        finally:
            await _cleanup(db_pool, bt_run_id)

    @pytest.mark.asyncio
    async def test_fvgrev_leaves_htfmr_open_when_off(self, db_pool, system_config):
        bt_run_id = uuid4()
        try:
            await _insert_backtest_run(db_pool, bt_run_id)
            htfmr_long = await _insert_open_trade(
                db_pool, direction="long", alert_source="HTFPVTSWP", bt_run_id=bt_run_id
            )
            service = _make_service(db_pool, system_config)

            new_trade = await _open_via_create_trade(
                service,
                alert=_make_alert("FVGREV", "bearish", htfmr=False),
                bt_run_id=bt_run_id,
                close_opposite=False,
            )

            assert new_trade is not None
            assert await _status(db_pool, htfmr_long) == "open"
            assert await _latest_exit_reason(db_pool, htfmr_long) is None
        finally:
            await _cleanup(db_pool, bt_run_id)
