"""
Unit tests for LevelRepository.

Tests use a real PostgreSQL database via testcontainers,
with each test isolated via transaction rollback.
"""

from datetime import date, datetime, timezone

import pytest

from repositories.levels import LevelRepository


class TestGetCurrentLevels:
    """Tests for get_current_levels method."""

    @pytest.mark.asyncio
    async def test_returns_latest_per_name(self, db_with_sample_data):
        """Should return only the most recent level for each name."""
        repo = LevelRepository(db_with_sample_data)

        levels = await repo.get_current_levels("SPX")

        # Should have 3 unique levels for SPX: prior_rth_high, prior_rth_low, 5m8EMA
        assert len(levels) == 3

        # Find prior_rth_high - should be the newer one (6055.00, not 6050.25)
        prev_high = next(l for l in levels if l["name"] == "prior_rth_high")
        assert float(prev_high["price"]) == 6055.00

    @pytest.mark.asyncio
    async def test_filters_by_ticker(self, db_with_sample_data):
        """Should only return levels for the specified ticker."""
        repo = LevelRepository(db_with_sample_data)

        spy_levels = await repo.get_current_levels("SPY")

        assert len(spy_levels) == 1
        assert spy_levels[0]["name"] == "prior_rth_high"
        assert float(spy_levels[0]["price"]) == 605.00

    @pytest.mark.asyncio
    async def test_returns_empty_for_unknown_ticker(self, db):
        """Should return empty list for ticker with no levels."""
        repo = LevelRepository(db)

        levels = await repo.get_current_levels("FAKE")

        assert levels == []

    @pytest.mark.asyncio
    async def test_normalizes_ticker_with_bang(self, db_with_sample_data):
        """Should strip '!' from ticker for lookup."""
        repo = LevelRepository(db_with_sample_data)

        # Insert a level with normalized ticker
        await db_with_sample_data.execute("""
            INSERT INTO levels (ticker, name, price, source, created_at)
            VALUES ('MES', 'TestLevel', 6000.00, 'KDL', NOW())
        """)

        # Query with '!' should find it
        levels = await repo.get_current_levels("MES!")

        assert len(levels) == 1
        assert levels[0]["name"] == "TestLevel"


class TestGetLevelByName:
    """Tests for get_level_by_name method."""

    @pytest.mark.asyncio
    async def test_returns_level_when_found(self, db_with_sample_data):
        """Should return the level when it exists."""
        repo = LevelRepository(db_with_sample_data)

        level = await repo.get_level_by_name("SPX", "prior_rth_low")

        assert level is not None
        assert level["name"] == "prior_rth_low"
        assert float(level["price"]) == 5980.50

    @pytest.mark.asyncio
    async def test_returns_none_when_not_found(self, db):
        """Should return None when level doesn't exist."""
        repo = LevelRepository(db)

        level = await repo.get_level_by_name("SPX", "NonExistent")

        assert level is None


class TestGetLevelsNearPrice:
    """Tests for get_levels_near_price method."""

    @pytest.mark.asyncio
    async def test_returns_levels_within_threshold(self, db_with_sample_data):
        """Should return levels within the distance threshold."""
        repo = LevelRepository(db_with_sample_data)

        # Price 6010, threshold 10 should find 5m8EMA (6010) and maybe others
        levels = await repo.get_levels_near_price("SPX", 6010.00, threshold=10.0)

        # Should find 5m8EMA at 6010.00 (distance 0)
        assert len(levels) >= 1
        level_names = [l["name"] for l in levels]
        assert "5m8EMA" in level_names

    @pytest.mark.asyncio
    async def test_excludes_levels_outside_threshold(self, db_with_sample_data):
        """Should not return levels outside the threshold."""
        repo = LevelRepository(db_with_sample_data)

        # Price 6000, threshold 5 should not find prior_rth_high (6055) or prior_rth_low (5980.50)
        levels = await repo.get_levels_near_price("SPX", 6000.00, threshold=5.0)

        level_names = [l["name"] for l in levels]
        assert "prior_rth_high" not in level_names
        assert "prior_rth_low" not in level_names

    @pytest.mark.asyncio
    async def test_orders_by_distance(self, db_with_sample_data):
        """Should return levels ordered by distance, closest first."""
        repo = LevelRepository(db_with_sample_data)

        # Use a large threshold to get multiple levels
        levels = await repo.get_levels_near_price("SPX", 6010.00, threshold=100.0)

        # Verify ordered by distance
        distances = [float(l["distance"]) for l in levels]
        assert distances == sorted(distances)


class TestSundayPriorDayLevels:
    """Prior RTH levels created at Sunday futures open must appear on Monday queries."""

    @pytest.mark.asyncio
    async def test_monday_query_finds_sunday_prior_rth_levels(self, db):
        """KDL fires at Sunday 3 PM PT (futures open). Monday query must find these."""
        repo = LevelRepository(db)

        # Sunday 2026-03-29 15:05 PT = 2026-03-29 22:05 UTC
        sunday_created = datetime(2026, 3, 29, 22, 5, 0, tzinfo=timezone.utc)
        # Monday ON level created during the session
        monday_created = datetime(2026, 3, 30, 13, 35, 0, tzinfo=timezone.utc)

        await db.execute(
            """
            INSERT INTO levels (ticker, name, display_name, price, source, created_at)
            VALUES
                ('MNQ', 'settlement', 'Settlement', 23280.00, 'KDL', $1),
                ('MNQ', 'prior_rth_high', 'Prior RTH High', 23664.25, 'KDL', $1),
                ('MNQ', 'on_high', 'Overnight High', 23580.00, 'KDL', $2)
            """,
            sunday_created,
            monday_created,
        )

        monday = date(2026, 3, 30)
        levels = await repo.get_current_levels("MNQ", monday)
        level_names = {l["name"] for l in levels}

        assert "settlement" in level_names, "Settlement from Sunday open must appear on Monday"
        assert "prior_rth_high" in level_names, "Prior RTH High from Sunday open must appear"
        assert "on_high" in level_names, "ON High from Monday session must appear"
