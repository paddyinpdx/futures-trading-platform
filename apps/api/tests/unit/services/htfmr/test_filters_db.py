"""DB-bound HTFMR filter + monitor tests (testcontainers).

Covers:
  - check_fvg_overlap returns True for same-direction same-ticker FVGREV
    inside the trailing window, False otherwise.
  - HTFMRTriggerMonitor source-dedup gate blocks a trigger when a recent
    same-direction LRCTAG OR HTFPVTSWP trade exists (the HTFMR origin
    pair is treated as one category for dedup).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import asyncpg
import pytest

from services.htfmr.monitor import HTFMRTriggerMonitor
from services.htfmr.setup import (
    PendingHTFMRSetup,
    SyntheticZone,
    check_fvg_overlap,
)


def _alert_ts() -> datetime:
    return datetime(2026, 5, 29, 14, 0, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
async def _wipe_trade_tables(unit_db_pool):
    """The shared unit_db_pool has no transaction-rollback, so tests
    pollute each other and the (ticker, source, bias, created_at) unique
    index on trade_alerts collides across tests. Wipe before each test.
    """
    async with unit_db_pool.acquire() as conn:
        await conn.execute("TRUNCATE keryx_trades CASCADE")
        await conn.execute("TRUNCATE trade_alerts CASCADE")
    yield


async def _insert_fvgrev(pool: asyncpg.Pool, *, bias: str, ticker: str, ts: datetime) -> None:
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO trade_alerts (created_at, ticker, source, bias, price, tv_alert_message, icons)
            VALUES ($1, $2, 'FVGREV', $3, 30000, 'FVGREV|test', '⚡')
            """,
            ts,
            ticker,
            bias,
        )


class TestFVGOverlap:
    @pytest.mark.asyncio
    async def test_match_blocks(self, unit_db_pool):
        ts = _alert_ts()
        await _insert_fvgrev(
            unit_db_pool, bias="bearish", ticker="MNQ", ts=ts - timedelta(minutes=30)
        )
        blocked = await check_fvg_overlap(
            unit_db_pool,
            ticker="MNQ",
            direction="bearish",
            alert_ts=ts,
            lookback_hr=2.0,
        )
        assert blocked is True

    @pytest.mark.asyncio
    async def test_outside_window_passes(self, unit_db_pool):
        ts = _alert_ts()
        await _insert_fvgrev(unit_db_pool, bias="bearish", ticker="MNQ", ts=ts - timedelta(hours=3))
        blocked = await check_fvg_overlap(
            unit_db_pool,
            ticker="MNQ",
            direction="bearish",
            alert_ts=ts,
            lookback_hr=2.0,
        )
        assert blocked is False

    @pytest.mark.asyncio
    async def test_different_direction_passes(self, unit_db_pool):
        ts = _alert_ts()
        await _insert_fvgrev(
            unit_db_pool, bias="bullish", ticker="MNQ", ts=ts - timedelta(minutes=10)
        )
        blocked = await check_fvg_overlap(
            unit_db_pool,
            ticker="MNQ",
            direction="bearish",
            alert_ts=ts,
            lookback_hr=2.0,
        )
        assert blocked is False

    @pytest.mark.asyncio
    async def test_different_ticker_passes(self, unit_db_pool):
        ts = _alert_ts()
        await _insert_fvgrev(
            unit_db_pool, bias="bearish", ticker="MES", ts=ts - timedelta(minutes=10)
        )
        blocked = await check_fvg_overlap(
            unit_db_pool,
            ticker="MNQ",
            direction="bearish",
            alert_ts=ts,
            lookback_hr=2.0,
        )
        assert blocked is False

    @pytest.mark.asyncio
    async def test_zero_lookback_disables(self, unit_db_pool):
        ts = _alert_ts()
        await _insert_fvgrev(
            unit_db_pool, bias="bearish", ticker="MNQ", ts=ts - timedelta(minutes=10)
        )
        blocked = await check_fvg_overlap(
            unit_db_pool,
            ticker="MNQ",
            direction="bearish",
            alert_ts=ts,
            lookback_hr=0.0,
        )
        assert blocked is False


def _short_setup() -> PendingHTFMRSetup:
    zone = SyntheticZone(near_edge=29995.0, far_edge=30045.0, near_offset=5.0, width=50.0)
    return PendingHTFMRSetup(
        alert_id=uuid4(),
        origin_source="LRCTAG",
        ticker="MNQ",
        direction="bearish",
        alert_price=30000.0,
        alert_ts=_alert_ts(),
        side="upper",
        zone=zone,
        expires_at=_alert_ts() + timedelta(hours=24),
        tp1_pts=120.0,
        tp2_pts=240.0,
        sl_pad_pts=60.0,
    )


async def _insert_origin_trade(
    pool: asyncpg.Pool,
    *,
    source: str,
    direction: str,
    ticker: str,
    opened_at: datetime,
) -> None:
    """Insert an alert + qualification + trade chain so the dedup JOIN finds it.

    keryx_trades has no `source` column — the source comes from a JOIN
    through trade_alert_qualifications → trade_alerts. The dedup query
    also uses `long`/`short` on trades vs. `bullish`/`bearish` on alerts.
    """
    from decimal import Decimal as _Decimal

    trade_direction = "long" if direction == "bullish" else "short"
    async with pool.acquire() as conn:
        alert_id = uuid4()
        await conn.execute(
            """
            INSERT INTO trade_alerts (id, created_at, ticker, source, bias, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6, 'test')
            """,
            alert_id,
            opened_at,
            ticker,
            source,
            direction,
            _Decimal("30000"),
        )
        qual_id = uuid4()
        await conn.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, qualification_details)
            VALUES ($1, $2, '{"action":"trade"}'::jsonb)
            """,
            qual_id,
            alert_id,
        )
        await conn.execute(
            """
            INSERT INTO keryx_trades (
                id, ticker, direction, entry_price, trading_account,
                status, initial_quantity, remaining_quantity,
                tighter_stop_triggered, manual, opened_at,
                trade_alert_qualification_id
            )
            VALUES ($1, $2, $3, 30000, 'Paper', 'open', 2, 2, FALSE, FALSE, $4, $5)
            """,
            uuid4(),
            ticker,
            trade_direction,
            opened_at,
            qual_id,
        )


class TestSourceDedup:
    @pytest.mark.asyncio
    async def test_recent_same_direction_lrctag_blocks(self, unit_db_pool):
        ts = _alert_ts()
        await _insert_origin_trade(
            unit_db_pool,
            source="LRCTAG",
            direction="bearish",
            ticker="MNQ",
            opened_at=ts - timedelta(minutes=60),
        )
        monitor = HTFMRTriggerMonitor(get_db_pool=lambda: unit_db_pool)
        monitor.set_dedup_window_min(180.0)
        blocked = await monitor._dedup_blocks_trigger(unit_db_pool, _short_setup(), ts, None)
        assert blocked is True

    @pytest.mark.asyncio
    async def test_recent_htfpvtswp_also_blocks_lrctag_setup(self, unit_db_pool):
        # The HTFMR dedup category spans the pair: a recent HTFPVTSWP trade
        # blocks a fresh LRCTAG trigger in the same direction.
        ts = _alert_ts()
        await _insert_origin_trade(
            unit_db_pool,
            source="HTFPVTSWP",
            direction="bearish",
            ticker="MNQ",
            opened_at=ts - timedelta(minutes=60),
        )
        monitor = HTFMRTriggerMonitor(get_db_pool=lambda: unit_db_pool)
        monitor.set_dedup_window_min(180.0)
        blocked = await monitor._dedup_blocks_trigger(unit_db_pool, _short_setup(), ts, None)
        assert blocked is True

    @pytest.mark.asyncio
    async def test_outside_window_passes(self, unit_db_pool):
        ts = _alert_ts()
        await _insert_origin_trade(
            unit_db_pool,
            source="LRCTAG",
            direction="bearish",
            ticker="MNQ",
            opened_at=ts - timedelta(minutes=240),
        )
        monitor = HTFMRTriggerMonitor(get_db_pool=lambda: unit_db_pool)
        monitor.set_dedup_window_min(180.0)
        blocked = await monitor._dedup_blocks_trigger(unit_db_pool, _short_setup(), ts, None)
        assert blocked is False

    @pytest.mark.asyncio
    async def test_other_direction_does_not_block(self, unit_db_pool):
        ts = _alert_ts()
        await _insert_origin_trade(
            unit_db_pool,
            source="LRCTAG",
            direction="bullish",
            ticker="MNQ",
            opened_at=ts - timedelta(minutes=60),
        )
        monitor = HTFMRTriggerMonitor(get_db_pool=lambda: unit_db_pool)
        monitor.set_dedup_window_min(180.0)
        blocked = await monitor._dedup_blocks_trigger(unit_db_pool, _short_setup(), ts, None)
        assert blocked is False

    @pytest.mark.asyncio
    async def test_other_source_does_not_block(self, unit_db_pool):
        # FVGREV is NOT in the HTFMR origin set, so a recent FVGREV trade
        # should NOT block an HTFMR trigger.
        ts = _alert_ts()
        await _insert_origin_trade(
            unit_db_pool,
            source="FVGREV",
            direction="bearish",  # mapped to 'short' inside the helper
            ticker="MNQ",
            opened_at=ts - timedelta(minutes=60),
        )
        monitor = HTFMRTriggerMonitor(get_db_pool=lambda: unit_db_pool)
        monitor.set_dedup_window_min(180.0)
        blocked = await monitor._dedup_blocks_trigger(unit_db_pool, _short_setup(), ts, None)
        assert blocked is False

    @pytest.mark.asyncio
    async def test_zero_window_disables_dedup(self, unit_db_pool):
        ts = _alert_ts()
        await _insert_origin_trade(
            unit_db_pool,
            source="LRCTAG",
            direction="bearish",
            ticker="MNQ",
            opened_at=ts - timedelta(minutes=1),
        )
        monitor = HTFMRTriggerMonitor(get_db_pool=lambda: unit_db_pool)
        monitor.set_dedup_window_min(0.0)
        blocked = await monitor._dedup_blocks_trigger(unit_db_pool, _short_setup(), ts, None)
        assert blocked is False

    @pytest.mark.asyncio
    async def test_backtest_scoping(self, unit_db_pool):
        # Live trades (backtest_run_id IS NULL) must not block a backtest
        # trigger, and vice versa — each scope dedups against its own trades.
        from uuid import uuid4 as _uuid4

        ts = _alert_ts()
        run_a = _uuid4()
        # Live trade in the window — should NOT block a backtest A trigger.
        await _insert_origin_trade(
            unit_db_pool,
            source="LRCTAG",
            direction="bearish",
            ticker="MNQ",
            opened_at=ts - timedelta(minutes=60),
        )
        monitor = HTFMRTriggerMonitor(get_db_pool=lambda: unit_db_pool)
        monitor.set_dedup_window_min(180.0)
        blocked = await monitor._dedup_blocks_trigger(unit_db_pool, _short_setup(), ts, run_a)
        assert blocked is False
