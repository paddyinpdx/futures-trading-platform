"""
Tests for soft-replace backfill behavior.

Verifies that:
- Old rows are marked as replaced (not deleted)
- Replaced rows are excluded from query results
- New rows insert correctly alongside replaced ones
- FK chains to trades remain intact
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest

from repositories.alerts import AlertRepository
from repositories.gaps import GapRepository
from repositories.levels import LevelRepository
from repositories.zones import ZoneRepository
from utils.time import session_range_utc


async def _insert_backfill_history(db, *, ticker: str = "MES", source: str = "KDL") -> int:
    """Insert a backfill_history record and return its id."""
    row = await db.fetchrow(
        """
        INSERT INTO backfill_history (ticker, source, data_range_start, data_range_end, row_count)
        VALUES ($1, $2, '2026-01-20', '2026-01-22', 10)
        RETURNING id
        """,
        ticker,
        source,
    )
    return int(row["id"])


# ── Levels ────────────────────────────────────────────────────────────────


class TestLevelsSoftReplace:
    """Tests for soft-replace on levels table."""

    @pytest.mark.asyncio
    async def test_soft_replace_marks_rows(self, db):
        """Replaced levels get replaced_by_backfill_id set."""
        ts = datetime(2026, 1, 22, 14, 30, tzinfo=timezone.utc)
        await db.execute(
            """
            INSERT INTO levels (ticker, name, price, source, display_name, created_at)
            VALUES ('MES', 'on_high', 6080, 'KDL', 'ON High', $1)
            """,
            ts,
        )
        bid = await _insert_backfill_history(db)
        repo = LevelRepository(db)

        count = await repo.soft_replace_by_source_ticker_daterange(
            ["KDL"], ["MES"], ts - timedelta(hours=1), ts + timedelta(hours=1), bid
        )
        assert count == 1

        # Row still exists but is marked replaced
        row = await db.fetchrow(
            "SELECT replaced_by_backfill_id FROM levels WHERE ticker = 'MES' AND name = 'on_high'"
        )
        assert row["replaced_by_backfill_id"] == bid

    @pytest.mark.asyncio
    async def test_replaced_levels_excluded_from_queries(self, db):
        """Replaced levels should not appear in get_current_levels."""
        ts = datetime(2026, 1, 22, 14, 30, tzinfo=timezone.utc)
        bid = await _insert_backfill_history(db)

        # Insert a replaced level and an active level
        await db.execute(
            """
            INSERT INTO levels (ticker, name, price, source, display_name, created_at, replaced_by_backfill_id)
            VALUES
                ('MES', 'on_high', 6080, 'KDL', 'ON High', $1, $2),
                ('MES', 'on_low', 5950, 'KDL', 'ON Low', $1, NULL)
            """,
            ts,
            bid,
        )

        repo = LevelRepository(db)
        levels = await repo.get_current_levels("MES")

        names = [l["name"] for l in levels]
        assert "on_low" in names
        assert "on_high" not in names

    @pytest.mark.asyncio
    async def test_new_level_inserts_alongside_replaced(self, db):
        """After replacing, a new level with the same key can be inserted."""
        ts = datetime(2026, 1, 22, 14, 30, tzinfo=timezone.utc)
        bid = await _insert_backfill_history(db)

        # Insert and soft-replace
        await db.execute(
            """
            INSERT INTO levels (ticker, name, price, source, display_name, created_at)
            VALUES ('MES', 'on_high', 6080, 'KDL', 'ON High', $1)
            """,
            ts,
        )
        repo = LevelRepository(db)
        await repo.soft_replace_by_source_ticker_daterange(
            ["KDL"], ["MES"], ts - timedelta(hours=1), ts + timedelta(hours=1), bid
        )

        # Insert new level with same key — should succeed (partial unique index)
        inserted = await repo.insert_backfill_levels(
            [
                {
                    "created_at": ts,
                    "ticker": "MES",
                    "name": "on_high",
                    "price": Decimal("6090"),
                    "source": "KDL",
                    "display_name": "ON High",
                    "tv_alert_message": "KDL|MES|on_high:6090",
                }
            ]
        )
        assert inserted == 1

        # Both rows exist in DB
        count = await db.fetchval(
            "SELECT COUNT(*) FROM levels WHERE ticker = 'MES' AND name = 'on_high'"
        )
        assert count == 2

        # Only the new one appears in queries
        levels = await repo.get_current_levels("MES")
        on_high = [l for l in levels if l["name"] == "on_high"]
        assert len(on_high) == 1
        assert float(on_high[0]["price"]) == 6090.0

    @pytest.mark.asyncio
    async def test_replaced_levels_excluded_from_get_level_price(self, db):
        """get_level_price should only return active levels."""
        ts = datetime(2026, 1, 22, 14, 30, tzinfo=timezone.utc)
        bid = await _insert_backfill_history(db)

        # Insert replaced level (old price) and active level (new price)
        await db.execute(
            """
            INSERT INTO levels (ticker, name, price, source, display_name, created_at, replaced_by_backfill_id)
            VALUES
                ('MES', 'settlement', 6000, 'KDL', 'Settlement', $1, $2),
                ('MES', 'settlement', 6050, 'KDL', 'Settlement', $1, NULL)
            """,
            ts,
            bid,
        )

        repo = LevelRepository(db)
        price = await repo.get_level_price("MES", "settlement")
        assert price == 6050.0

    @pytest.mark.asyncio
    async def test_replaced_levels_excluded_from_historical_lookup(self, db):
        """get_level_price with as_of_time should only return active levels."""
        ts = datetime(2026, 1, 22, 14, 30, tzinfo=timezone.utc)
        bid = await _insert_backfill_history(db)

        await db.execute(
            """
            INSERT INTO levels (ticker, name, price, source, display_name, created_at, replaced_by_backfill_id)
            VALUES
                ('MES', 'on_high', 6080, 'KDL', 'ON High', $1, $2),
                ('MES', 'on_high', 6090, 'KDL', 'ON High', $1, NULL)
            """,
            ts,
            bid,
        )

        repo = LevelRepository(db)
        price = await repo.get_level_price("MES", "on_high", as_of_time=ts + timedelta(hours=1))
        assert price == 6090.0

    @pytest.mark.asyncio
    async def test_double_replace_is_idempotent(self, db):
        """Running soft-replace twice doesn't re-mark already-replaced rows."""
        ts = datetime(2026, 1, 22, 14, 30, tzinfo=timezone.utc)
        bid1 = await _insert_backfill_history(db)
        bid2 = await _insert_backfill_history(db)

        await db.execute(
            """
            INSERT INTO levels (ticker, name, price, source, display_name, created_at)
            VALUES ('MES', 'on_high', 6080, 'KDL', 'ON High', $1)
            """,
            ts,
        )

        repo = LevelRepository(db)
        count1 = await repo.soft_replace_by_source_ticker_daterange(
            ["KDL"], ["MES"], ts - timedelta(hours=1), ts + timedelta(hours=1), bid1
        )
        count2 = await repo.soft_replace_by_source_ticker_daterange(
            ["KDL"], ["MES"], ts - timedelta(hours=1), ts + timedelta(hours=1), bid2
        )

        assert count1 == 1
        assert count2 == 0  # Already replaced, not touched again

    @pytest.mark.asyncio
    async def test_soft_replace_scoped_by_names_leaves_siblings_alone(self, db):
        """When ``names`` is supplied, only rows whose name matches are replaced.

        Covers the split-CSV case: a CSV that covers only a subset of a source's
        level names (e.g. RVW Daily-only) should not clobber siblings under the
        same source (rvw_w/m/q/y).
        """
        ts = datetime(2026, 1, 22, 14, 30, tzinfo=timezone.utc)
        await db.execute(
            """
            INSERT INTO levels (ticker, name, price, source, display_name, created_at)
            VALUES
                ('MNQ', 'rvw_d', 20000, 'RVW', 'Daily VWAP',     $1),
                ('MNQ', 'rvw_w', 20005, 'RVW', 'Weekly VWAP',    $1),
                ('MNQ', 'rvw_m', 20010, 'RVW', 'Monthly VWAP',   $1),
                ('MNQ', 'rvw_q', 20020, 'RVW', 'Quarterly VWAP', $1),
                ('MNQ', 'rvw_y', 20030, 'RVW', 'Yearly VWAP',    $1)
            """,
            ts,
        )
        bid = await _insert_backfill_history(db, ticker="MNQ", source="RVW")
        repo = LevelRepository(db)

        count = await repo.soft_replace_by_source_ticker_daterange(
            ["RVW"],
            ["MNQ"],
            ts - timedelta(hours=1),
            ts + timedelta(hours=1),
            bid,
            names=["rvw_d"],
        )
        assert count == 1

        rows = await db.fetch(
            """
            SELECT name, replaced_by_backfill_id
            FROM levels
            WHERE ticker = 'MNQ' AND source = 'RVW'
            ORDER BY name
            """
        )
        status = {r["name"]: r["replaced_by_backfill_id"] for r in rows}
        assert status["rvw_d"] == bid
        assert status["rvw_w"] is None
        assert status["rvw_m"] is None
        assert status["rvw_q"] is None
        assert status["rvw_y"] is None

    @pytest.mark.asyncio
    async def test_soft_replace_empty_names_is_unscoped(self, db):
        """``names=None`` and ``names=[]`` both mean 'replace every matching row'.

        Preserves the old single-source-covers-all semantics for callers that
        don't need name-level scoping (e.g. KDL backfills where every CSV
        contains every KDL level).
        """
        ts = datetime(2026, 1, 22, 14, 30, tzinfo=timezone.utc)
        await db.execute(
            """
            INSERT INTO levels (ticker, name, price, source, display_name, created_at)
            VALUES
                ('MES', 'on_high',   6080, 'KDL', 'ON High',    $1),
                ('MES', 'on_low',    5950, 'KDL', 'ON Low',     $1),
                ('MES', 'settlement', 6000, 'KDL', 'Settlement', $1)
            """,
            ts,
        )
        bid = await _insert_backfill_history(db)
        repo = LevelRepository(db)

        count = await repo.soft_replace_by_source_ticker_daterange(
            ["KDL"],
            ["MES"],
            ts - timedelta(hours=1),
            ts + timedelta(hours=1),
            bid,
            names=[],
        )
        assert count == 3


# ── Zones ─────────────────────────────────────────────────────────────────


class TestZonesSoftReplace:
    """Tests for soft-replace on zones table."""

    @pytest.mark.asyncio
    async def test_soft_replace_zones(self, db):
        """Replaced zones get replaced_by_backfill_id set."""
        ts = datetime(2026, 1, 22, 14, 30, tzinfo=timezone.utc)
        await db.execute(
            """
            INSERT INTO zones (ticker, name, top_price, bottom_price, created_at)
            VALUES ('MES', 'demand', 6020, 6015, $1)
            """,
            ts,
        )
        bid = await _insert_backfill_history(db)
        repo = ZoneRepository(db)

        count = await repo.soft_replace_by_name_ticker_daterange(
            ["MES"], ["demand"], ts - timedelta(hours=1), ts + timedelta(hours=1), bid
        )
        assert count == 1

    @pytest.mark.asyncio
    async def test_replaced_zones_excluded_from_queries(self, db):
        """Replaced zones should not appear in get_zones_at_time."""
        ts = datetime(2026, 1, 22, 14, 30, tzinfo=timezone.utc)
        bid = await _insert_backfill_history(db)

        await db.execute(
            """
            INSERT INTO zones (ticker, name, top_price, bottom_price, created_at, replaced_by_backfill_id)
            VALUES
                ('MES', 'demand', 6020, 6015, $1, $2),
                ('MES', 'supply', 6050, 6045, $1, NULL)
            """,
            ts,
            bid,
        )

        repo = ZoneRepository(db)
        zones = await repo.get_zones_at_time("MES", ts + timedelta(hours=1))

        names = [z["name"] for z in zones]
        assert "supply" in names
        assert "demand" not in names

    @pytest.mark.asyncio
    async def test_replaced_zones_excluded_from_containing_price(self, db):
        """get_zones_containing_price should only return active zones."""
        ts = datetime(2026, 1, 22, 14, 30, tzinfo=timezone.utc)
        bid = await _insert_backfill_history(db)

        await db.execute(
            """
            INSERT INTO zones (ticker, name, top_price, bottom_price, created_at, replaced_by_backfill_id)
            VALUES ('MES', 'demand', 6020, 6015, $1, $2)
            """,
            ts,
            bid,
        )

        repo = ZoneRepository(db)
        zones = await repo.get_zones_containing_price("MES", 6017.0)
        assert len(zones) == 0


# ── Trade Alerts ──────────────────────────────────────────────────────────


class TestTradeAlertsSoftReplace:
    """Tests for soft-replace on trade_alerts table."""

    @pytest.mark.asyncio
    async def test_soft_replace_marks_alerts(self, db):
        """Replaced trade alerts get replaced_by_backfill_id set."""
        ts = datetime(2026, 1, 22, 14, 30, tzinfo=timezone.utc)
        alert_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, bias, price, tv_alert_message, created_at)
            VALUES ($1, 'MES', 'REV', 'bullish', 6050, 'REV|MES|bullish|6050', $2)
            """,
            alert_id,
            ts,
        )
        bid = await _insert_backfill_history(db, source="REV")
        repo = AlertRepository(db)

        count = await repo.soft_replace_trade_alerts_for_backfill(
            ["REV"], ["MES"], ts - timedelta(hours=1), ts + timedelta(hours=1), bid
        )
        assert count == 1

        # Alert still exists but is marked replaced
        row = await db.fetchrow(
            "SELECT replaced_by_backfill_id FROM trade_alerts WHERE id = $1", alert_id
        )
        assert row["replaced_by_backfill_id"] == bid

    @pytest.mark.asyncio
    async def test_replaced_alerts_excluded_from_backfill_query(self, db):
        """Default alert_origin='backfill' returns active backfill rows only.

        Setup mimics post-backfill state: a soft-replaced live row (replaced_by_backfill_id
        set, no created_by_backfill_id) and an active backfill row (created_by_backfill_id
        set, no replaced_by_backfill_id). The backfill-default BT query returns only the
        latter.
        """
        ts = datetime(2026, 1, 22, 14, 30, tzinfo=timezone.utc)
        bid = await _insert_backfill_history(db, source="REV")

        await db.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, bias, price, tv_alert_message,
                                       created_at, replaced_by_backfill_id, created_by_backfill_id)
            VALUES
                ($1, 'MES', 'REV', 'bullish', 6050, 'REV|MES|bullish|6050', $3, $4, NULL),
                ($2, 'MES', 'REV', 'bearish', 6030, 'REV|MES|bearish|6030', $3, NULL, $4)
            """,
            uuid4(),
            uuid4(),
            ts,
            bid,
        )

        repo = AlertRepository(db)
        s_start, s_end = session_range_utc(ts.date())
        # Default (alert_origin="backfill") returns ONLY the backfill-inserted row.
        alerts = await repo.get_trade_alerts_for_backtest(s_start, s_end)

        assert len(alerts) == 1
        assert alerts[0]["bias"] == "bearish"


class TestAlertOriginFilter:
    """Tests for the alert_origin parameter on get_trade_alerts_for_backtest.

    Covers the BT-engine split between backfill-only (default) and live-only
    replay. Migration 155 added `created_by_backfill_id` to distinguish the
    two structurally — these tests pin the filter behavior.
    """

    @pytest.mark.asyncio
    async def test_backfill_origin_excludes_pure_live_rows(self, db):
        """alert_origin='backfill' must NOT return live-received rows (no backfill id)."""
        ts = datetime(2026, 2, 3, 14, 30, tzinfo=timezone.utc)
        live_id = uuid4()

        # Live row: both backfill columns NULL.
        await db.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, bias, price, tv_alert_message, created_at)
            VALUES ($1, 'MES', 'FVGREV', 'bullish', 6050, 'FVGREV|...|bullish|6050', $2)
            """,
            live_id,
            ts,
        )

        repo = AlertRepository(db)
        s_start, s_end = session_range_utc(ts.date())
        alerts = await repo.get_trade_alerts_for_backtest(s_start, s_end, alert_origin="backfill")

        assert alerts == []

    @pytest.mark.asyncio
    async def test_live_origin_returns_pure_live_rows(self, db):
        """alert_origin='live' returns live-received rows."""
        ts = datetime(2026, 2, 3, 14, 30, tzinfo=timezone.utc)
        live_id = uuid4()

        await db.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, bias, price, tv_alert_message, created_at)
            VALUES ($1, 'MES', 'FVGREV', 'bullish', 6050, 'FVGREV|...|bullish|6050', $2)
            """,
            live_id,
            ts,
        )

        repo = AlertRepository(db)
        s_start, s_end = session_range_utc(ts.date())
        alerts = await repo.get_trade_alerts_for_backtest(s_start, s_end, alert_origin="live")

        assert len(alerts) == 1
        assert alerts[0]["bias"] == "bullish"

    @pytest.mark.asyncio
    async def test_live_origin_includes_soft_replaced_live_rows(self, db):
        """alert_origin='live' must include live rows even after a backfill soft-replaced them.

        This is the load-bearing property: live alerts are preserved across backfill so
        BT can replay them after the fact.
        """
        ts = datetime(2026, 2, 3, 14, 30, tzinfo=timezone.utc)
        replaced_live_id = uuid4()
        bid = await _insert_backfill_history(db, source="FVGREV")

        # Live row that has been soft-replaced by a later backfill.
        await db.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, bias, price, tv_alert_message,
                                       created_at, replaced_by_backfill_id, created_by_backfill_id)
            VALUES ($1, 'MES', 'FVGREV', 'bullish', 6050, 'FVGREV|...|bullish|6050',
                    $2, $3, NULL)
            """,
            replaced_live_id,
            ts,
            bid,
        )

        repo = AlertRepository(db)
        s_start, s_end = session_range_utc(ts.date())
        alerts = await repo.get_trade_alerts_for_backtest(s_start, s_end, alert_origin="live")

        assert len(alerts) == 1
        assert str(alerts[0]["id"]) == str(replaced_live_id)

    @pytest.mark.asyncio
    async def test_backfill_origin_returns_only_active_backfill_rows(self, db):
        """alert_origin='backfill' returns backfill rows that haven't been replaced themselves.

        Setup: a backfill row from an earlier batch (B1) that a later batch (B2) has since
        replaced, plus a fresh active backfill row from B2. Only the B2-active row should
        come back.
        """
        ts = datetime(2026, 2, 3, 14, 30, tzinfo=timezone.utc)
        bid1 = await _insert_backfill_history(db, source="FVGREV")
        bid2 = await _insert_backfill_history(db, source="FVGREV")

        old_bf_id = uuid4()
        new_bf_id = uuid4()
        # B1-inserted, B2-replaced (should be excluded — B1 row is no longer active).
        await db.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, bias, price, tv_alert_message,
                                       created_at, created_by_backfill_id, replaced_by_backfill_id)
            VALUES ($1, 'MES', 'FVGREV', 'bullish', 6050, 'FVGREV|...|6050',
                    $2, $3, $4)
            """,
            old_bf_id,
            ts,
            bid1,
            bid2,
        )
        # B2-inserted, currently active.
        await db.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, bias, price, tv_alert_message,
                                       created_at, created_by_backfill_id, replaced_by_backfill_id)
            VALUES ($1, 'MES', 'FVGREV', 'bearish', 6030, 'FVGREV|...|6030',
                    $2, $3, NULL)
            """,
            new_bf_id,
            ts,
            bid2,
        )

        repo = AlertRepository(db)
        s_start, s_end = session_range_utc(ts.date())
        alerts = await repo.get_trade_alerts_for_backtest(s_start, s_end, alert_origin="backfill")

        assert len(alerts) == 1
        assert str(alerts[0]["id"]) == str(new_bf_id)

    @pytest.mark.asyncio
    async def test_backfill_and_live_are_disjoint(self, db):
        """For any given date range, alert_origin='backfill' and 'live' return disjoint sets."""
        ts = datetime(2026, 2, 3, 14, 30, tzinfo=timezone.utc)
        bid = await _insert_backfill_history(db, source="FVGREV")
        live_id = uuid4()
        bf_id = uuid4()

        # One live row, one backfill row, both within the same session.
        await db.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, bias, price, tv_alert_message,
                                       created_at, created_by_backfill_id)
            VALUES
                ($1, 'MES', 'FVGREV', 'bullish', 6050, 'FVGREV|...|6050a', $3, NULL),
                ($2, 'MES', 'FVGREV', 'bearish', 6030, 'FVGREV|...|6030b', $3 + interval '1 minute', $4)
            """,
            live_id,
            bf_id,
            ts,
            bid,
        )

        repo = AlertRepository(db)
        s_start, s_end = session_range_utc(ts.date())
        bf_alerts = await repo.get_trade_alerts_for_backtest(
            s_start, s_end, alert_origin="backfill"
        )
        live_alerts = await repo.get_trade_alerts_for_backtest(s_start, s_end, alert_origin="live")

        bf_ids = {str(a["id"]) for a in bf_alerts}
        live_ids = {str(a["id"]) for a in live_alerts}

        assert bf_ids == {str(bf_id)}
        assert live_ids == {str(live_id)}
        assert bf_ids.isdisjoint(live_ids)

    @pytest.mark.asyncio
    async def test_insert_backfill_trade_alert_sets_created_by_backfill_id(self, db):
        """insert_backfill_trade_alert must populate created_by_backfill_id from the FK arg."""
        ts = datetime(2026, 2, 3, 14, 30, tzinfo=timezone.utc)
        bid = await _insert_backfill_history(db, source="FVGREV")
        repo = AlertRepository(db)

        alert_id = await repo.insert_backfill_trade_alert(
            created_at=ts,
            ticker="MES",
            source="FVGREV",
            direction="bullish",
            price=Decimal("6050.0"),
            tv_alert_message="FVGREV|...|6050",
            backfill_history_id=bid,
        )

        row = await db.fetchrow(
            "SELECT created_by_backfill_id, replaced_by_backfill_id FROM trade_alerts WHERE id = $1",
            alert_id,
        )
        assert row is not None
        assert row["created_by_backfill_id"] == bid
        assert row["replaced_by_backfill_id"] is None

    @pytest.mark.asyncio
    async def test_invalid_alert_origin_raises(self, db):
        """alert_origin must be one of the two literals — invalid values fail fast."""
        repo = AlertRepository(db)
        s_start, s_end = session_range_utc(datetime(2026, 2, 3, tzinfo=timezone.utc).date())
        with pytest.raises(ValueError, match="Invalid alert_origin"):
            await repo.get_trade_alerts_for_backtest(
                s_start,
                s_end,
                alert_origin="bogus",  # noqa
            )

    @pytest.mark.asyncio
    async def test_soft_replace_preserves_backtest_trades(self, db):
        """Backtest trades and qualifications are left intact when alerts are replaced."""
        ts = datetime(2026, 1, 22, 14, 30, tzinfo=timezone.utc)
        alert_id = uuid4()
        qual_id = uuid4()
        trade_id = uuid4()
        run_id = uuid4()

        # Create alert → qualification → backtest trade chain
        await db.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, bias, price, tv_alert_message, created_at)
            VALUES ($1, 'MES', 'REV', 'bullish', 6050, 'REV|MES|bullish|6050', $2)
            """,
            alert_id,
            ts,
        )
        await db.execute(
            """
            INSERT INTO trading_profiles (name, settings)
            VALUES ('test_profile', '{"position": {"ticker": "MES", "quantity": 1}}')
            ON CONFLICT DO NOTHING
            """
        )
        await db.execute(
            """
            INSERT INTO backtest_runs (id, profile_name, status, date_range_start, date_range_end, config_snapshot)
            VALUES ($1, 'test_profile', 'completed', '2026-01-22', '2026-01-22', '{}')
            """,
            run_id,
        )
        await db.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, backtest_run_id)
            VALUES ($1, $2, $3)
            """,
            qual_id,
            alert_id,
            run_id,
        )
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, direction, entry_price, status, backtest_run_id,
                                trade_alert_qualification_id, exit_settings, trading_account)
            VALUES ($1, 'MES', 'long', 6050, 'closed', $2, $3, '{}', 'test')
            """,
            trade_id,
            run_id,
            qual_id,
        )

        bid = await _insert_backfill_history(db, source="REV")
        repo = AlertRepository(db)

        await repo.soft_replace_trade_alerts_for_backfill(
            ["REV"], ["MES"], ts - timedelta(hours=1), ts + timedelta(hours=1), bid
        )

        # Backtest trade still exists with FK intact
        trade = await db.fetchrow("SELECT * FROM keryx_trades WHERE id = $1", trade_id)
        assert trade is not None
        assert trade["trade_alert_qualification_id"] == qual_id

        # Qualification still exists
        qual = await db.fetchrow("SELECT * FROM trade_alert_qualifications WHERE id = $1", qual_id)
        assert qual is not None

        # Alert is marked replaced
        alert_row = await db.fetchrow("SELECT * FROM trade_alerts WHERE id = $1", alert_id)
        assert alert_row is not None
        assert alert_row["replaced_by_backfill_id"] == bid

    @pytest.mark.asyncio
    async def test_soft_replace_preserves_live_trades(self, db):
        """Live trades and their qualification FKs are left intact."""
        ts = datetime(2026, 1, 22, 14, 30, tzinfo=timezone.utc)
        alert_id = uuid4()
        qual_id = uuid4()
        trade_id = uuid4()

        await db.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, bias, price, tv_alert_message, created_at)
            VALUES ($1, 'MES', 'REV', 'bullish', 6050, 'REV|MES|bullish|6050', $2)
            """,
            alert_id,
            ts,
        )
        await db.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id)
            VALUES ($1, $2)
            """,
            qual_id,
            alert_id,
        )
        await db.execute(
            """
            INSERT INTO keryx_trades (id, ticker, direction, entry_price, status,
                                trade_alert_qualification_id, exit_settings, trading_account)
            VALUES ($1, 'MES', 'long', 6050, 'closed', $2, '{}', 'test')
            """,
            trade_id,
            qual_id,
        )

        bid = await _insert_backfill_history(db, source="REV")
        repo = AlertRepository(db)

        await repo.soft_replace_trade_alerts_for_backfill(
            ["REV"], ["MES"], ts - timedelta(hours=1), ts + timedelta(hours=1), bid
        )

        # Live trade still exists with FK intact
        trade = await db.fetchrow("SELECT * FROM keryx_trades WHERE id = $1", trade_id)
        assert trade is not None
        assert trade["trade_alert_qualification_id"] == qual_id

        # Alert is marked replaced
        alert = await db.fetchrow("SELECT * FROM trade_alerts WHERE id = $1", alert_id)
        assert alert is not None
        assert alert["replaced_by_backfill_id"] == bid


# ── Gaps ──────────────────────────────────────────────────────────────────


class TestGapsSoftReplace:
    """Tests for soft-replace on gaps table."""

    @pytest.mark.asyncio
    async def test_soft_replace_gaps(self, db):
        """Replaced gaps get replaced_by_backfill_id set."""
        ts = datetime(2026, 1, 22, 14, 30, tzinfo=timezone.utc)
        await db.execute(
            """
            INSERT INTO gaps (ticker, distance, direction, fill_price, created_at)
            VALUES ('MES', 25.5, 'up', 5970, $1)
            """,
            ts,
        )
        bid = await _insert_backfill_history(db)
        repo = AlertRepository(db)

        count = await repo.soft_replace_gaps_for_backfill(
            ["MES"], ts - timedelta(hours=1), ts + timedelta(hours=1), bid
        )
        assert count == 1

    @pytest.mark.asyncio
    async def test_replaced_gaps_excluded_from_current(self, db):
        """GapRepository.get_current_gap should only return active gaps."""
        ts = datetime(2026, 1, 22, 14, 30, tzinfo=timezone.utc)
        bid = await _insert_backfill_history(db)

        await db.execute(
            """
            INSERT INTO gaps (ticker, distance, direction, fill_price, created_at, replaced_by_backfill_id)
            VALUES ('MES', 25.5, 'up', 5970, $1, $2)
            """,
            ts,
            bid,
        )

        repo = GapRepository(db)
        gap = await repo.get_current_gap("MES")
        assert gap is None

    @pytest.mark.asyncio
    async def test_replaced_gaps_excluded_from_active(self, db):
        """GapRepository.get_active_gaps should only return active gaps."""
        ts = datetime(2026, 1, 22, 14, 30, tzinfo=timezone.utc)
        bid = await _insert_backfill_history(db)

        # Insert one replaced and one active gap
        await db.execute(
            """
            INSERT INTO gaps (ticker, distance, direction, fill_price, created_at, replaced_by_backfill_id)
            VALUES
                ('MES', 25.5, 'up', 5970, $1, $2),
                ('MNQ', 100, 'down', 21500, $1, NULL)
            """,
            ts,
            bid,
        )

        repo = GapRepository(db)
        gaps = await repo.get_active_gaps()
        assert len(gaps) == 1
        assert gaps[0]["ticker"] == "MNQ"

    @pytest.mark.asyncio
    async def test_insert_backfill_gap(self, db):
        """insert_backfill_gap should insert successfully."""
        ts = datetime(2026, 1, 22, 14, 30, tzinfo=timezone.utc)
        repo = AlertRepository(db)

        inserted = await repo.insert_backfill_gap(
            ts, "MES", Decimal("25.5"), "up", Decimal("5970"), "KDL|MES|gap:25.5"
        )
        assert inserted is True

    @pytest.mark.asyncio
    async def test_insert_gap_after_replace(self, db):
        """After soft-replacing, a new gap with same key can be inserted."""
        ts = datetime(2026, 1, 22, 14, 30, tzinfo=timezone.utc)
        bid = await _insert_backfill_history(db)

        # Insert and soft-replace
        await db.execute(
            """
            INSERT INTO gaps (ticker, distance, direction, fill_price, created_at)
            VALUES ('MES', 25.5, 'up', 5970, $1)
            """,
            ts,
        )
        repo = AlertRepository(db)
        await repo.soft_replace_gaps_for_backfill(
            ["MES"], ts - timedelta(hours=1), ts + timedelta(hours=1), bid
        )

        # Insert new gap with same key — should succeed
        inserted = await repo.insert_backfill_gap(
            ts, "MES", Decimal("30"), "down", Decimal("6000"), "KDL|MES|gap:30"
        )
        assert inserted is True

        # Only active gap returned
        gap_repo = GapRepository(db)
        gap = await gap_repo.get_current_gap("MES")
        assert gap is not None
        assert float(gap["distance"]) == 30.0

    @pytest.mark.asyncio
    async def test_store_gap_skips_replaced(self, db):
        """Live store_gap should not mark replaced gaps as filled."""
        ts = datetime(2026, 1, 22, 14, 30, tzinfo=timezone.utc)
        bid = await _insert_backfill_history(db)

        # Insert a replaced unfilled gap
        await db.execute(
            """
            INSERT INTO gaps (ticker, distance, direction, fill_price, created_at, replaced_by_backfill_id)
            VALUES ('MES', 25.5, 'up', 5970, $1, $2)
            """,
            ts,
            bid,
        )

        # store_gap marks previous unfilled gaps as filled — but should skip replaced ones
        repo = AlertRepository(db)
        await repo.store_gap("MES", 30.0, "down", 6000.0, "KDL|MES|gap")

        # The replaced gap should still have filled_at = NULL
        row = await db.fetchrow(
            "SELECT filled_at FROM gaps WHERE ticker = 'MES' AND replaced_by_backfill_id = $1",
            bid,
        )
        assert row["filled_at"] is None


# ── Replaced Gaps in History ──────────────────────────────────────────────


class TestGapHistory:
    """Tests for gap history with replaced rows."""

    @pytest.mark.asyncio
    async def test_replaced_gaps_excluded_from_history(self, db):
        """get_history should only return active gaps."""
        ts = datetime(2026, 1, 22, 14, 30, tzinfo=timezone.utc)
        bid = await _insert_backfill_history(db)

        await db.execute(
            """
            INSERT INTO gaps (ticker, distance, direction, fill_price, created_at, replaced_by_backfill_id)
            VALUES
                ('MES', 25.5, 'up', 5970, $1, $2),
                ('MES', 30, 'down', 6000, $1, NULL)
            """,
            ts,
            bid,
        )

        repo = GapRepository(db)
        history = await repo.get_history("MES")
        assert len(history) == 1
        assert float(history[0]["distance"]) == 30.0
