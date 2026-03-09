"""
Integration tests for REV-as-exit feature.

When `rev_as_exit` is enabled, REV/REVM alerts act as exit signals:
- Close opposing FVGREV trades (direction_change)
- Close opposing REV/REVM trades (same source family)
- Do NOT open a new trade

Uses real database (db_pool fixture), real TradeService.
Only mock: price_provider, ProfileConfigService.
"""

from datetime import datetime
from decimal import Decimal
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from constants.market import PT_TZ
from context import TimeContext
from repositories import Repositories
from schemas.trading_profiles import PositionSettings
from services.trading.trade_service import TradeService

PT = PT_TZ


def _profile_settings(rev_as_exit: bool = True, only_close_rev: bool = True) -> dict:
    return {
        "position": {"ticker": "MES", "quantity": 1},
        "qualification": {
            "gates": {},
            "alert_types": {"rev": {"enabled": True}, "fvgrev": {"enabled": True}},
        },
        "management": {
            "exit_settings": {"stop_loss": {"initial": 10.0}},
            "max_open_contracts_rth": 5,
            "last_entry_time_during_rth": "12:30",
            "only_close_rev_on_dir_change": only_close_rev,
            "rev_as_exit": rev_as_exit,
        },
    }


POSITION_CONFIG = PositionSettings(ticker="MES", quantity=1)
EXIT_SETTINGS_CONFIG = {"stop_loss": {"initial": 10.0}}


async def _insert_backtest_run(db_pool, run_id, settings: dict) -> None:
    """Insert a minimal backtest_runs row to satisfy FK constraints."""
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
    """Insert an open trade linked to a trade_alert of the given source."""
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
    """Remove test data in correct FK order."""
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


class TestRevAsExit:
    """Tests for rev_as_exit behavior via close_opposing_for_rev_exit()."""

    @pytest.mark.asyncio
    async def test_rev_closes_opposing_fvgrev_trade(self, db_pool, system_config):
        """REV long closes existing FVGREV short via close_opposing_for_rev_exit."""
        bt_run_id = uuid4()
        trade_ids, alert_ids, qual_ids = [], [], []

        try:
            settings = _profile_settings(rev_as_exit=True)
            await _insert_backtest_run(db_pool, bt_run_id, settings)

            tid, aid, qid = await _insert_trade_with_source(
                db_pool, source="FVGREV", direction="short", backtest_run_id=bt_run_id
            )
            trade_ids.append(tid)
            alert_ids.append(aid)
            qual_ids.append(qid)

            service = _make_service(db_pool, system_config)
            tc = TimeContext(
                ticker="MES",
                current_time=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            )

            closed = await service.close_opposing_for_rev_exit(
                ticker="MES",
                direction="bullish",
                source="REV",
                time_context=tc,
                backtest_run_id=str(bt_run_id),
            )

            assert closed == 1, "Should close 1 opposing FVGREV trade"

            row = await db_pool.fetchrow("SELECT status FROM trades WHERE id = $1", tid)
            assert row["status"] == "closed", "FVGREV short should be closed by REV-as-exit"

        finally:
            all_trades = await db_pool.fetch(
                "SELECT id FROM trades WHERE backtest_run_id = $1", bt_run_id
            )
            for t in all_trades:
                if t["id"] not in trade_ids:
                    trade_ids.append(t["id"])
            await _cleanup(db_pool, trade_ids, alert_ids, qual_ids, bt_run_id)

    @pytest.mark.asyncio
    async def test_rev_closes_opposing_rev_trade(self, db_pool, system_config):
        """REV long also closes existing REV short (same family)."""
        bt_run_id = uuid4()
        trade_ids, alert_ids, qual_ids = [], [], []

        try:
            settings = _profile_settings(rev_as_exit=True)
            await _insert_backtest_run(db_pool, bt_run_id, settings)

            tid, aid, qid = await _insert_trade_with_source(
                db_pool, source="REV", direction="short", backtest_run_id=bt_run_id
            )
            trade_ids.append(tid)
            alert_ids.append(aid)
            qual_ids.append(qid)

            service = _make_service(db_pool, system_config)
            tc = TimeContext(
                ticker="MES",
                current_time=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            )

            closed = await service.close_opposing_for_rev_exit(
                ticker="MES",
                direction="bullish",
                source="REV",
                time_context=tc,
                backtest_run_id=str(bt_run_id),
            )

            assert closed == 1, "Should close 1 opposing REV trade"

            row = await db_pool.fetchrow("SELECT status FROM trades WHERE id = $1", tid)
            assert row["status"] == "closed"

        finally:
            all_trades = await db_pool.fetch(
                "SELECT id FROM trades WHERE backtest_run_id = $1", bt_run_id
            )
            for t in all_trades:
                if t["id"] not in trade_ids:
                    trade_ids.append(t["id"])
            await _cleanup(db_pool, trade_ids, alert_ids, qual_ids, bt_run_id)

    @pytest.mark.asyncio
    async def test_rev_does_not_close_same_direction_trades(self, db_pool, system_config):
        """REV long does NOT close existing FVGREV long (same direction)."""
        bt_run_id = uuid4()
        trade_ids, alert_ids, qual_ids = [], [], []

        try:
            settings = _profile_settings(rev_as_exit=True)
            await _insert_backtest_run(db_pool, bt_run_id, settings)

            tid, aid, qid = await _insert_trade_with_source(
                db_pool, source="FVGREV", direction="long", backtest_run_id=bt_run_id
            )
            trade_ids.append(tid)
            alert_ids.append(aid)
            qual_ids.append(qid)

            service = _make_service(db_pool, system_config)
            tc = TimeContext(
                ticker="MES",
                current_time=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            )

            closed = await service.close_opposing_for_rev_exit(
                ticker="MES",
                direction="bullish",
                source="REV",
                time_context=tc,
                backtest_run_id=str(bt_run_id),
            )

            assert closed == 0, "Should not close same-direction trades"

            row = await db_pool.fetchrow("SELECT status FROM trades WHERE id = $1", tid)
            assert row["status"] == "open", "FVGREV long should survive REV long (same direction)"

        finally:
            all_trades = await db_pool.fetch(
                "SELECT id FROM trades WHERE backtest_run_id = $1", bt_run_id
            )
            for t in all_trades:
                if t["id"] not in trade_ids:
                    trade_ids.append(t["id"])
            await _cleanup(db_pool, trade_ids, alert_ids, qual_ids, bt_run_id)

    @pytest.mark.asyncio
    async def test_rev_does_not_close_unrelated_source_trades(self, db_pool, system_config):
        """REV long does NOT close opposing MAC short (unrelated source)."""
        bt_run_id = uuid4()
        trade_ids, alert_ids, qual_ids = [], [], []

        try:
            settings = _profile_settings(rev_as_exit=True)
            await _insert_backtest_run(db_pool, bt_run_id, settings)

            tid, aid, qid = await _insert_trade_with_source(
                db_pool, source="MAC", direction="short", backtest_run_id=bt_run_id
            )
            trade_ids.append(tid)
            alert_ids.append(aid)
            qual_ids.append(qid)

            service = _make_service(db_pool, system_config)
            tc = TimeContext(
                ticker="MES",
                current_time=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            )

            closed = await service.close_opposing_for_rev_exit(
                ticker="MES",
                direction="bullish",
                source="REV",
                time_context=tc,
                backtest_run_id=str(bt_run_id),
            )

            assert closed == 0, "Should not close MAC trades"

            row = await db_pool.fetchrow("SELECT status FROM trades WHERE id = $1", tid)
            assert row["status"] == "open", "MAC short should survive REV-as-exit"

        finally:
            all_trades = await db_pool.fetch(
                "SELECT id FROM trades WHERE backtest_run_id = $1", bt_run_id
            )
            for t in all_trades:
                if t["id"] not in trade_ids:
                    trade_ids.append(t["id"])
            await _cleanup(db_pool, trade_ids, alert_ids, qual_ids, bt_run_id)

    @pytest.mark.asyncio
    async def test_rev_closes_mixed_opposing_trades(self, db_pool, system_config):
        """REV long closes opposing FVGREV + REV shorts, preserves MAC short."""
        bt_run_id = uuid4()
        trade_ids, alert_ids, qual_ids = [], [], []

        try:
            settings = _profile_settings(rev_as_exit=True)
            await _insert_backtest_run(db_pool, bt_run_id, settings)

            # FVGREV short — should be closed
            tid_fvg, aid_fvg, qid_fvg = await _insert_trade_with_source(
                db_pool, source="FVGREV", direction="short", backtest_run_id=bt_run_id
            )
            trade_ids.append(tid_fvg)
            alert_ids.append(aid_fvg)
            qual_ids.append(qid_fvg)

            # REV short — should be closed
            tid_rev, aid_rev, qid_rev = await _insert_trade_with_source(
                db_pool,
                source="REV",
                direction="short",
                backtest_run_id=bt_run_id,
                opened_at=datetime(2026, 2, 10, 7, 35, tzinfo=PT),
            )
            trade_ids.append(tid_rev)
            alert_ids.append(aid_rev)
            qual_ids.append(qid_rev)

            # MAC short — should survive
            tid_mac, aid_mac, qid_mac = await _insert_trade_with_source(
                db_pool,
                source="MAC",
                direction="short",
                backtest_run_id=bt_run_id,
                opened_at=datetime(2026, 2, 10, 7, 40, tzinfo=PT),
            )
            trade_ids.append(tid_mac)
            alert_ids.append(aid_mac)
            qual_ids.append(qid_mac)

            service = _make_service(db_pool, system_config)
            tc = TimeContext(
                ticker="MES",
                current_time=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            )

            closed = await service.close_opposing_for_rev_exit(
                ticker="MES",
                direction="bullish",
                source="REV",
                time_context=tc,
                backtest_run_id=str(bt_run_id),
            )

            assert closed == 2, "Should close FVGREV + REV shorts"

            row_fvg = await db_pool.fetchrow("SELECT status FROM trades WHERE id = $1", tid_fvg)
            assert row_fvg["status"] == "closed", "FVGREV short should be closed"

            row_rev = await db_pool.fetchrow("SELECT status FROM trades WHERE id = $1", tid_rev)
            assert row_rev["status"] == "closed", "REV short should be closed"

            row_mac = await db_pool.fetchrow("SELECT status FROM trades WHERE id = $1", tid_mac)
            assert row_mac["status"] == "open", "MAC short should survive"

        finally:
            all_trades = await db_pool.fetch(
                "SELECT id FROM trades WHERE backtest_run_id = $1", bt_run_id
            )
            for t in all_trades:
                if t["id"] not in trade_ids:
                    trade_ids.append(t["id"])
            await _cleanup(db_pool, trade_ids, alert_ids, qual_ids, bt_run_id)

    @pytest.mark.asyncio
    async def test_no_opposing_trades_returns_zero(self, db_pool, system_config):
        """When no opposing trades exist, returns 0."""
        bt_run_id = uuid4()
        trade_ids, alert_ids, qual_ids = [], [], []

        try:
            settings = _profile_settings(rev_as_exit=True)
            await _insert_backtest_run(db_pool, bt_run_id, settings)

            service = _make_service(db_pool, system_config)
            tc = TimeContext(
                ticker="MES",
                current_time=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            )

            closed = await service.close_opposing_for_rev_exit(
                ticker="MES",
                direction="bullish",
                source="REV",
                time_context=tc,
                backtest_run_id=str(bt_run_id),
            )

            assert closed == 0

        finally:
            await _cleanup(db_pool, trade_ids, alert_ids, qual_ids, bt_run_id)

    @pytest.mark.asyncio
    async def test_revm_closes_opposing_fvgrev(self, db_pool, system_config):
        """REVM (same REV family) also triggers close-only on FVGREV."""
        bt_run_id = uuid4()
        trade_ids, alert_ids, qual_ids = [], [], []

        try:
            settings = _profile_settings(rev_as_exit=True)
            await _insert_backtest_run(db_pool, bt_run_id, settings)

            tid, aid, qid = await _insert_trade_with_source(
                db_pool, source="FVGREV", direction="short", backtest_run_id=bt_run_id
            )
            trade_ids.append(tid)
            alert_ids.append(aid)
            qual_ids.append(qid)

            service = _make_service(db_pool, system_config)
            tc = TimeContext(
                ticker="MES",
                current_time=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            )

            closed = await service.close_opposing_for_rev_exit(
                ticker="MES",
                direction="bullish",
                source="REVM",
                time_context=tc,
                backtest_run_id=str(bt_run_id),
            )

            assert closed == 1
            row = await db_pool.fetchrow("SELECT status FROM trades WHERE id = $1", tid)
            assert row["status"] == "closed"

        finally:
            all_trades = await db_pool.fetch(
                "SELECT id FROM trades WHERE backtest_run_id = $1", bt_run_id
            )
            for t in all_trades:
                if t["id"] not in trade_ids:
                    trade_ids.append(t["id"])
            await _cleanup(db_pool, trade_ids, alert_ids, qual_ids, bt_run_id)
