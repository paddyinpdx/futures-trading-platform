"""
Tests for AlertRepository.relink_orphaned_trades.

Verifies that live trades orphaned by CSV backfill (qualification NULLed out)
are re-linked to newly-inserted alerts by matching on timestamp + ticker +
source + direction.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest

from repositories.alerts import AlertRepository


async def _insert_alert(
    db, *, ticker="MNQ", source="FVGREV", direction="bullish", price=24400.0, created_at=None
):
    """Insert a trade alert, return its UUID."""
    alert_id = uuid4()
    if created_at is None:
        created_at = datetime(2026, 3, 25, 8, 2, 0, tzinfo=timezone.utc)
    await db.execute(
        """
        INSERT INTO trade_alerts (id, ticker, source, direction, price, tv_alert_message, created_at)
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        """,
        alert_id,
        ticker,
        source,
        direction,
        Decimal(str(price)),
        f"{source}|{ticker}|{direction}|{price}",
        created_at,
    )
    return alert_id


async def _insert_qualification(db, alert_id):
    """Insert a qualification for an alert, return its UUID."""
    qual_id = uuid4()
    await db.execute(
        """
        INSERT INTO trade_alert_qualifications (id, trade_alert_id, qualification_details)
        VALUES ($1, $2, '{"action": "trade", "tags": []}'::jsonb)
        """,
        qual_id,
        alert_id,
    )
    return qual_id


async def _insert_trade(
    db, *, ticker="MNQ", direction="long", entry_price=24400.0, opened_at=None, qual_id=None
):
    """Insert a trade, return its UUID."""
    trade_id = uuid4()
    if opened_at is None:
        opened_at = datetime(2026, 3, 25, 8, 3, 0, tzinfo=timezone.utc)
    await db.execute(
        """
        INSERT INTO trades (id, ticker, direction, entry_price, trading_account,
            status, opened_at, trade_alert_qualification_id, quantity,
            remaining_quantity, initial_quantity, exit_settings)
        VALUES ($1, $2, $3, $4, 'Test', 'closed', $5, $6, 1, 0, 1, '{}')
        """,
        trade_id,
        ticker,
        direction,
        Decimal(str(entry_price)),
        opened_at,
        qual_id,
    )
    return trade_id


class TestRelinkOrphanedTrades:
    """Tests for relink_orphaned_trades method."""

    @pytest.mark.asyncio
    async def test_relinks_orphaned_trade(self, db):
        """An orphaned trade should be re-linked to a matching new alert."""
        ts = datetime(2026, 3, 25, 8, 2, 0, tzinfo=timezone.utc)

        # Insert new alert (as if just backfilled)
        alert_id = await _insert_alert(db, created_at=ts)

        # Insert orphaned trade (qualification NULLed by prior backfill deletion)
        trade_id = await _insert_trade(
            db,
            opened_at=ts + timedelta(seconds=30),
            qual_id=None,
        )

        repo = AlertRepository(db)
        relinked = await repo.relink_orphaned_trades(
            ["FVGREV"],
            ["MNQ"],
            ts - timedelta(hours=1),
            ts + timedelta(hours=1),
        )

        assert relinked == 1

        # Verify trade now has a qualification linked to the new alert
        row = await db.fetchrow(
            "SELECT trade_alert_qualification_id FROM trades WHERE id = $1",
            trade_id,
        )
        assert row["trade_alert_qualification_id"] is not None

        # Verify the qualification points to the correct alert
        qual_row = await db.fetchrow(
            "SELECT trade_alert_id FROM trade_alert_qualifications WHERE id = $1",
            row["trade_alert_qualification_id"],
        )
        assert qual_row["trade_alert_id"] == alert_id

    @pytest.mark.asyncio
    async def test_does_not_relink_already_linked_trade(self, db):
        """A trade with an existing qualification should not be re-linked."""
        ts = datetime(2026, 3, 25, 8, 2, 0, tzinfo=timezone.utc)

        alert_id = await _insert_alert(db, created_at=ts)
        qual_id = await _insert_qualification(db, alert_id)

        # Trade is properly linked — not orphaned
        await _insert_trade(db, opened_at=ts + timedelta(seconds=30), qual_id=qual_id)

        repo = AlertRepository(db)
        relinked = await repo.relink_orphaned_trades(
            ["FVGREV"],
            ["MNQ"],
            ts - timedelta(hours=1),
            ts + timedelta(hours=1),
        )

        assert relinked == 0

    @pytest.mark.asyncio
    async def test_does_not_relink_backtest_trade(self, db):
        """Backtest trades should not be re-linked (they get deleted and re-created)."""
        ts = datetime(2026, 3, 25, 8, 2, 0, tzinfo=timezone.utc)

        await _insert_alert(db, created_at=ts)

        # Create a backtest run for the FK
        run_id = uuid4()
        await db.execute(
            """
            INSERT INTO backtest_runs (id, config_snapshot, date_range_start, date_range_end)
            VALUES ($1, '{}'::jsonb, $2, $2)
            """,
            run_id,
            ts.date(),
        )

        # Orphaned backtest trade
        await _insert_trade(db, opened_at=ts + timedelta(seconds=30), qual_id=None)
        # Set backtest_run_id separately to avoid adding it to the helper
        await db.execute(
            "UPDATE trades SET backtest_run_id = $1 WHERE backtest_run_id IS NULL",
            run_id,
        )

        repo = AlertRepository(db)
        relinked = await repo.relink_orphaned_trades(
            ["FVGREV"],
            ["MNQ"],
            ts - timedelta(hours=1),
            ts + timedelta(hours=1),
        )

        assert relinked == 0

    @pytest.mark.asyncio
    async def test_does_not_relink_when_no_matching_alert(self, db):
        """Orphaned trade with no matching alert should not be re-linked."""
        ts = datetime(2026, 3, 25, 8, 2, 0, tzinfo=timezone.utc)

        # Alert for wrong ticker
        await _insert_alert(db, ticker="MES", created_at=ts)

        # Orphaned MNQ trade
        await _insert_trade(db, opened_at=ts + timedelta(seconds=30), qual_id=None)

        repo = AlertRepository(db)
        relinked = await repo.relink_orphaned_trades(
            ["FVGREV"],
            ["MNQ"],
            ts - timedelta(hours=1),
            ts + timedelta(hours=1),
        )

        assert relinked == 0

    @pytest.mark.asyncio
    async def test_does_not_relink_when_timestamp_too_far(self, db):
        """Alert more than 2 minutes from trade open should not match."""
        ts = datetime(2026, 3, 25, 8, 2, 0, tzinfo=timezone.utc)

        await _insert_alert(db, created_at=ts)

        # Trade opened 5 minutes after alert — too far
        await _insert_trade(
            db,
            opened_at=ts + timedelta(minutes=5),
            qual_id=None,
        )

        repo = AlertRepository(db)
        relinked = await repo.relink_orphaned_trades(
            ["FVGREV"],
            ["MNQ"],
            ts - timedelta(hours=1),
            ts + timedelta(hours=1),
        )

        assert relinked == 0

    @pytest.mark.asyncio
    async def test_relinks_multiple_orphaned_trades(self, db):
        """Multiple orphaned trades should each re-link to their matching alert."""
        ts1 = datetime(2026, 3, 25, 8, 2, 0, tzinfo=timezone.utc)
        ts2 = datetime(2026, 3, 25, 14, 30, 0, tzinfo=timezone.utc)

        await _insert_alert(db, direction="bullish", created_at=ts1)
        await _insert_alert(db, direction="bearish", created_at=ts2, price=24500.0)

        await _insert_trade(
            db,
            direction="long",
            opened_at=ts1 + timedelta(seconds=45),
            qual_id=None,
        )
        await _insert_trade(
            db,
            direction="short",
            entry_price=24500.0,
            opened_at=ts2 + timedelta(seconds=30),
            qual_id=None,
        )

        repo = AlertRepository(db)
        relinked = await repo.relink_orphaned_trades(
            ["FVGREV"],
            ["MNQ"],
            ts1 - timedelta(hours=1),
            ts2 + timedelta(hours=1),
        )

        assert relinked == 2

    @pytest.mark.asyncio
    async def test_empty_sources_returns_zero(self, db):
        """Empty sources list should return 0 without querying."""
        repo = AlertRepository(db)
        assert (
            await repo.relink_orphaned_trades(
                [], ["MNQ"], datetime.now(timezone.utc), datetime.now(timezone.utc)
            )
            == 0
        )

    @pytest.mark.asyncio
    async def test_empty_tickers_returns_zero(self, db):
        """Empty tickers list should return 0 without querying."""
        repo = AlertRepository(db)
        assert (
            await repo.relink_orphaned_trades(
                ["FVGREV"], [], datetime.now(timezone.utc), datetime.now(timezone.utc)
            )
            == 0
        )
