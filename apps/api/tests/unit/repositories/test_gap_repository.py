"""
Unit tests for GapRepository.

Tests use a real PostgreSQL database via testcontainers,
with each test isolated via transaction rollback.
"""

from uuid import uuid4

import pytest

from repositories.gaps import GapRepository
from utils.time import session_start_pt, today_pt


@pytest.fixture
async def db_with_gaps(db):
    """Database connection with sample gap data.

    Anchors fixture timestamps to the current trading session boundary
    rather than NOW(), so `get_today_gap` (session-window query) works
    regardless of weekday/time-of-day. Without this, NOW() falls outside
    today's session window during off-hours (e.g., Sunday before 3PM PT).
    """
    # 1 hour into the current session — guaranteed inside session_range_utc(today_pt())
    in_session = session_start_pt(today_pt())  # tz-aware
    await db.execute(
        """
        INSERT INTO gaps (ticker, distance, direction, fill_price, created_at)
        VALUES
            ('SPX', 10.5, 'up', 6050.00, $1::timestamptz + INTERVAL '1 hour'),
            ('SPX', 5.25, 'down', 6000.00, $1::timestamptz - INTERVAL '1 day'),
            ('SPY', 1.50, 'up', 605.00, $1::timestamptz + INTERVAL '1 hour')
        """,
        in_session,
    )

    # Insert a filled gap (created 2 sessions ago, filled 1 session ago)
    await db.execute(
        """
        INSERT INTO gaps (ticker, distance, direction, fill_price, created_at, filled_at)
        VALUES ('SPX', 8.0, 'up', 5990.00, $1::timestamptz - INTERVAL '2 days', $1::timestamptz - INTERVAL '1 day')
        """,
        in_session,
    )

    yield db


class TestGetCurrentGap:
    """Tests for get_current_gap method."""

    @pytest.mark.asyncio
    async def test_returns_unfilled_gap(self, db_with_gaps):
        """Should return the most recent unfilled gap."""
        repo = GapRepository(db_with_gaps)

        gap = await repo.get_current_gap("SPX")

        assert gap is not None
        assert gap["ticker"] == "SPX"
        assert float(gap["distance"]) == 10.5
        assert gap["direction"] == "up"
        assert gap["fill_price"] is not None

    @pytest.mark.asyncio
    async def test_returns_none_when_no_unfilled_gap(self, db):
        """Should return None when no unfilled gap exists."""
        repo = GapRepository(db)

        # Insert only a filled gap
        await db.execute("""
            INSERT INTO gaps (ticker, distance, direction, fill_price, created_at, filled_at)
            VALUES ('SPX', 5.0, 'up', 6000.00, NOW(), NOW())
        """)

        gap = await repo.get_current_gap("SPX")

        assert gap is None

    @pytest.mark.asyncio
    async def test_filters_by_ticker(self, db_with_gaps):
        """Should return gap for specified ticker only."""
        repo = GapRepository(db_with_gaps)

        spy_gap = await repo.get_current_gap("SPY")

        assert spy_gap is not None
        assert spy_gap["ticker"] == "SPY"
        assert float(spy_gap["distance"]) == 1.5

    @pytest.mark.asyncio
    async def test_normalizes_ticker(self, db_with_gaps):
        """Should strip '!' from ticker."""
        repo = GapRepository(db_with_gaps)

        # Insert with normalized ticker
        await db_with_gaps.execute("""
            INSERT INTO gaps (ticker, distance, direction, fill_price, created_at)
            VALUES ('MES', 3.0, 'down', 6020.00, NOW())
        """)

        gap = await repo.get_current_gap("MES!")

        assert gap is not None
        assert float(gap["distance"]) == 3.0


class TestGetTodayGap:
    """Tests for get_today_gap method."""

    @pytest.mark.asyncio
    async def test_returns_today_gap(self, db_with_gaps):
        """Should return gap created today."""
        repo = GapRepository(db_with_gaps)

        gap = await repo.get_today_gap("SPX")

        # The first SPX gap was created with NOW()
        assert gap is not None
        assert gap["ticker"] == "SPX"

    @pytest.mark.asyncio
    async def test_returns_none_when_no_today_gap(self, db):
        """Should return None when no gap created today."""
        repo = GapRepository(db)

        # Insert gap from 2 days ago (outside current session boundary)
        await db.execute("""
            INSERT INTO gaps (ticker, distance, direction, fill_price, created_at)
            VALUES ('SPX', 5.0, 'up', 6000.00, NOW() - INTERVAL '2 days')
        """)

        gap = await repo.get_today_gap("SPX")

        assert gap is None


class TestGetHistory:
    """Tests for get_history method."""

    @pytest.mark.asyncio
    async def test_returns_all_gaps_for_ticker(self, db_with_gaps):
        """Should return all gaps for the ticker."""
        repo = GapRepository(db_with_gaps)

        gaps = await repo.get_history("SPX")

        # 3 SPX gaps total (2 unfilled + 1 filled)
        assert len(gaps) == 3

    @pytest.mark.asyncio
    async def test_respects_limit(self, db_with_gaps):
        """Should respect the limit parameter."""
        repo = GapRepository(db_with_gaps)

        gaps = await repo.get_history("SPX", limit=1)

        assert len(gaps) == 1

    @pytest.mark.asyncio
    async def test_orders_by_created_at_desc(self, db_with_gaps):
        """Should return gaps ordered by created_at descending."""
        repo = GapRepository(db_with_gaps)

        gaps = await repo.get_history("SPX")

        # Newest first
        for i in range(len(gaps) - 1):
            assert gaps[i]["created_at"] >= gaps[i + 1]["created_at"]


class TestMarkFilled:
    """Tests for mark_filled method."""

    @pytest.mark.asyncio
    async def test_marks_gap_as_filled(self, db_with_gaps):
        """Should mark an unfilled gap as filled."""
        repo = GapRepository(db_with_gaps)

        # Get the current unfilled gap
        gap = await repo.get_current_gap("SPX")
        assert gap is not None

        result = await repo.mark_filled(gap["id"])

        assert result is True

        # Verify it's filled
        updated = await db_with_gaps.fetchrow("SELECT filled_at FROM gaps WHERE id = $1", gap["id"])
        assert updated["filled_at"] is not None

    @pytest.mark.asyncio
    async def test_returns_false_for_already_filled(self, db):
        """Should return False for already filled gap."""
        repo = GapRepository(db)

        # Insert already filled gap
        gap_id = uuid4()
        await db.execute(
            """
            INSERT INTO gaps (id, ticker, distance, direction, fill_price, created_at, filled_at)
            VALUES ($1, 'SPX', 5.0, 'up', 6000.00, NOW(), NOW())
        """,
            gap_id,
        )

        result = await repo.mark_filled(gap_id)

        assert result is False

    @pytest.mark.asyncio
    async def test_returns_false_for_nonexistent(self, db):
        """Should return False for nonexistent gap."""
        repo = GapRepository(db)

        result = await repo.mark_filled(uuid4())

        assert result is False
