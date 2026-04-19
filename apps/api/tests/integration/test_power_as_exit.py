"""
Integration tests for POWER (PWR) exit behavior.

Mirrors test_rev_as_exit.py for the power-move.pine integration:

- PWR alerts always close opposing PWR trades (POWER_FAMILY mutual close)
- Whether they also close opposing FVGREV is gated by FVGREV's
  `power_dc_exit_enabled` flag (defaults False)
- PWR alerts NEVER close REV/REVM/MAC trades

Uses real database (db_pool fixture), real TradeService.
Only mock: price_provider.
"""

from datetime import datetime
from decimal import Decimal
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from constants.market import PT_TZ
from context import TimeContext
from repositories import Repositories
from services.trading.trade_service import TradeService

PT = PT_TZ


def _profile_settings() -> dict:
    """Profile with PWR enabled and FVGREV enabled (for cross-source exit tests)."""
    return {
        "position": {"ticker": "MES", "quantity": 1},
        "qualification": {
            "gates": {},
            "alert_types": {
                "rev": {"enabled": False},
                "fvgrev": {"enabled": True, "power_dc_exit_enabled": False},
                "pwr": {"enabled": True},
            },
        },
        "management": {
            "exit_settings": {"stop_loss": {"initial": 10.0}},
            "max_open_contracts_rth": 5,
            "last_entry_time_during_rth": "12:30",
        },
    }


async def _insert_backtest_run(db_pool, run_id, settings: dict) -> None:
    import json

    await db_pool.execute(
        """
        INSERT INTO backtest_runs (id, config_snapshot, date_range_start, date_range_end)
        VALUES ($1, $2::jsonb, $3, $3)
        """,
        run_id,
        json.dumps(settings),
        datetime(2026, 2, 10).date(),
    )


async def _insert_trade_with_source(
    db_pool,
    *,
    source: str,
    direction: str = "short",
    entry_price: float = 6000.0,
    backtest_run_id,
    opened_at: datetime | None = None,
):
    """Insert an open trade backed by a trade_alert of the given source."""
    alert_id = uuid4()
    qual_id = uuid4()
    trade_id = uuid4()
    if opened_at is None:
        opened_at = datetime(2026, 2, 10, 7, 30, tzinfo=PT)

    await db_pool.execute(
        """
        INSERT INTO trade_alerts (id, ticker, source, direction, price, tv_alert_message, created_at)
        VALUES ($1, 'MES', $2, $3, $4, $5, $6)
        """,
        alert_id,
        source,
        "bearish" if direction in ("short", "bearish") else "bullish",
        Decimal(str(entry_price)),
        f"{source} test alert",
        opened_at,
    )

    await db_pool.execute(
        """
        INSERT INTO trade_alert_qualifications (id, trade_alert_id)
        VALUES ($1, $2)
        """,
        qual_id,
        alert_id,
    )

    resolved_direction = "short" if direction in ("short", "bearish") else "long"
    stop_price = entry_price + 10 if resolved_direction == "short" else entry_price - 10

    await db_pool.execute(
        """
        INSERT INTO trades (
            id, ticker, direction, entry_price, trading_account,
            status, opened_at, backtest_run_id,
            trade_alert_qualification_id, exit_settings
        ) VALUES ($1, 'MES', $2, $3, 'Backtest', 'open', $4, $5, $6, $7)
        """,
        trade_id,
        resolved_direction,
        Decimal(str(entry_price)),
        opened_at,
        backtest_run_id,
        qual_id,
        f'{{"stop_loss": {{"price": {stop_price}}}}}',
    )
    return trade_id, alert_id, qual_id


async def _cleanup(db_pool, trade_ids, alert_ids, qual_ids, backtest_run_id) -> None:
    for tid in trade_ids:
        await db_pool.execute("DELETE FROM trades WHERE id = $1", tid)
    for qid in qual_ids:
        await db_pool.execute("DELETE FROM trade_alert_qualifications WHERE id = $1", qid)
    for aid in alert_ids:
        await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", aid)
    if backtest_run_id:
        await db_pool.execute("DELETE FROM backtest_runs WHERE id = $1", backtest_run_id)


def _make_service(db_pool, system_config, entry_price: float = 6000.0):
    mock_price = AsyncMock()
    mock_price.get_price = AsyncMock(return_value=entry_price)
    repos = Repositories(db_pool)
    service = TradeService(db_pool, system_config, price_provider=mock_price)
    service.repos = repos
    service.trade_repo = repos.trades
    return service


class TestPowerAsExit:
    """End-to-end behavior of close_opposing_for_power_exit() with real DB."""

    @pytest.mark.asyncio
    async def test_pwr_closes_opposing_pwr_trade(self, db_pool, system_config):
        """PWR long closes existing PWR short (POWER_FAMILY mutual close)."""
        bt_run_id = uuid4()
        trade_ids, alert_ids, qual_ids = [], [], []

        try:
            await _insert_backtest_run(db_pool, bt_run_id, _profile_settings())

            tid, aid, qid = await _insert_trade_with_source(
                db_pool, source="PWR", direction="short", backtest_run_id=bt_run_id
            )
            trade_ids.append(tid)
            alert_ids.append(aid)
            qual_ids.append(qid)

            service = _make_service(db_pool, system_config)
            tc = TimeContext(
                ticker="MES",
                current_time=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            )

            closed = await service.close_opposing_for_power_exit(
                ticker="MES",
                direction="bullish",
                source="PWR",
                time_context=tc,
                backtest_run_id=str(bt_run_id),
            )

            assert closed == 1, "Should close 1 opposing PWR trade"

            row = await db_pool.fetchrow("SELECT status FROM trades WHERE id = $1", tid)
            assert row["status"] == "closed", "PWR short should be closed by opposing PWR"

        finally:
            extras = await db_pool.fetch(
                "SELECT id FROM trades WHERE backtest_run_id = $1", bt_run_id
            )
            for t in extras:
                if t["id"] not in trade_ids:
                    trade_ids.append(t["id"])
            await _cleanup(db_pool, trade_ids, alert_ids, qual_ids, bt_run_id)

    @pytest.mark.asyncio
    async def test_pwr_does_not_close_fvgrev_when_flag_off(self, db_pool, system_config):
        """include_fvgrev=False: opposing FVGREV trade SURVIVES a PWR exit."""
        bt_run_id = uuid4()
        trade_ids, alert_ids, qual_ids = [], [], []

        try:
            await _insert_backtest_run(db_pool, bt_run_id, _profile_settings())

            fvg_tid, fvg_aid, fvg_qid = await _insert_trade_with_source(
                db_pool, source="FVGREV", direction="short", backtest_run_id=bt_run_id
            )
            trade_ids.append(fvg_tid)
            alert_ids.append(fvg_aid)
            qual_ids.append(fvg_qid)

            service = _make_service(db_pool, system_config)
            tc = TimeContext(
                ticker="MES",
                current_time=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            )

            closed = await service.close_opposing_for_power_exit(
                ticker="MES",
                direction="bullish",
                source="PWR",
                time_context=tc,
                backtest_run_id=str(bt_run_id),
                include_fvgrev=False,
            )

            assert closed == 0, "FVGREV should NOT be closed when include_fvgrev=False"

            row = await db_pool.fetchrow("SELECT status FROM trades WHERE id = $1", fvg_tid)
            assert row["status"] == "open", "FVGREV short must remain open"

        finally:
            await _cleanup(db_pool, trade_ids, alert_ids, qual_ids, bt_run_id)

    @pytest.mark.asyncio
    async def test_pwr_closes_fvgrev_when_flag_on(self, db_pool, system_config):
        """include_fvgrev=True: opposing FVGREV trade IS closed by PWR exit."""
        bt_run_id = uuid4()
        trade_ids, alert_ids, qual_ids = [], [], []

        try:
            await _insert_backtest_run(db_pool, bt_run_id, _profile_settings())

            fvg_tid, fvg_aid, fvg_qid = await _insert_trade_with_source(
                db_pool, source="FVGREV", direction="short", backtest_run_id=bt_run_id
            )
            trade_ids.append(fvg_tid)
            alert_ids.append(fvg_aid)
            qual_ids.append(fvg_qid)

            service = _make_service(db_pool, system_config)
            tc = TimeContext(
                ticker="MES",
                current_time=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            )

            closed = await service.close_opposing_for_power_exit(
                ticker="MES",
                direction="bullish",
                source="PWR",
                time_context=tc,
                backtest_run_id=str(bt_run_id),
                include_fvgrev=True,
            )

            assert closed == 1, "FVGREV must be closed when include_fvgrev=True"

            row = await db_pool.fetchrow("SELECT status FROM trades WHERE id = $1", fvg_tid)
            assert row["status"] == "closed", "FVGREV short must be closed by PWR exit"

        finally:
            await _cleanup(db_pool, trade_ids, alert_ids, qual_ids, bt_run_id)

    @pytest.mark.asyncio
    async def test_pwr_never_closes_rev_or_mac(self, db_pool, system_config):
        """PWR exit must not touch REV/REVM/MAC trades, even with include_fvgrev=True."""
        bt_run_id = uuid4()
        trade_ids, alert_ids, qual_ids = [], [], []

        try:
            await _insert_backtest_run(db_pool, bt_run_id, _profile_settings())

            rev_tid, rev_aid, rev_qid = await _insert_trade_with_source(
                db_pool, source="REV", direction="short", backtest_run_id=bt_run_id
            )
            mac_tid, mac_aid, mac_qid = await _insert_trade_with_source(
                db_pool, source="MAC", direction="short", backtest_run_id=bt_run_id
            )
            trade_ids.extend([rev_tid, mac_tid])
            alert_ids.extend([rev_aid, mac_aid])
            qual_ids.extend([rev_qid, mac_qid])

            service = _make_service(db_pool, system_config)
            tc = TimeContext(
                ticker="MES",
                current_time=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            )

            closed = await service.close_opposing_for_power_exit(
                ticker="MES",
                direction="bullish",
                source="PWR",
                time_context=tc,
                backtest_run_id=str(bt_run_id),
                include_fvgrev=True,  # even with FVGREV gating on
            )

            assert closed == 0, "REV/MAC must NOT be closed by PWR exit"

            for tid in (rev_tid, mac_tid):
                row = await db_pool.fetchrow("SELECT status FROM trades WHERE id = $1", tid)
                assert row["status"] == "open", f"trade {tid} should still be open"

        finally:
            await _cleanup(db_pool, trade_ids, alert_ids, qual_ids, bt_run_id)

    @pytest.mark.asyncio
    async def test_pwr_does_not_close_same_direction_pwr(self, db_pool, system_config):
        """Same-direction PWR is not closed (sanity check)."""
        bt_run_id = uuid4()
        trade_ids, alert_ids, qual_ids = [], [], []

        try:
            await _insert_backtest_run(db_pool, bt_run_id, _profile_settings())

            tid, aid, qid = await _insert_trade_with_source(
                db_pool, source="PWR", direction="long", backtest_run_id=bt_run_id
            )
            trade_ids.append(tid)
            alert_ids.append(aid)
            qual_ids.append(qid)

            service = _make_service(db_pool, system_config)
            tc = TimeContext(
                ticker="MES",
                current_time=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            )

            closed = await service.close_opposing_for_power_exit(
                ticker="MES",
                direction="bullish",  # same as the open long trade
                source="PWR",
                time_context=tc,
                backtest_run_id=str(bt_run_id),
            )

            assert closed == 0, "Same-direction PWR must not be closed"

            row = await db_pool.fetchrow("SELECT status FROM trades WHERE id = $1", tid)
            assert row["status"] == "open"

        finally:
            await _cleanup(db_pool, trade_ids, alert_ids, qual_ids, bt_run_id)
