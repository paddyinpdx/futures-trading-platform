"""
Integration tests for market conditions lookup functions.

Tests the SPX fallback logic and staleness checks for ConditionsRepository
methods get_latest() and get_at_time().
"""

from datetime import datetime, timedelta

import pytest
import pytz

from repositories.conditions import ConditionsRepository


@pytest.fixture
async def db_with_conditions(db):
    """Seed database with market conditions for testing."""
    # Clear any existing conditions
    await db.execute("DELETE FROM conditions")

    now = datetime.now(pytz.UTC)

    # Insert fresh MES1 conditions (2 minutes ago)
    await db.execute(
        """
        INSERT INTO conditions (
            ticker, opinion_score, overextension, momentum_state,
            volatility_percentile, price_deviation, volume_surge,
            price_structure, time_multiplier, session_progress, created_at
        ) VALUES (
            $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11
        )
        """,
        "MES1",
        7.5,
        1.2,
        "BullAccel",
        65,
        0.15,
        True,  # volume_surge is boolean
        "bullish",
        1.0,
        50,  # session_progress is integer
        now - timedelta(minutes=2),
    )

    # Insert stale SPX conditions (15 minutes ago - beyond 10 min threshold)
    await db.execute(
        """
        INSERT INTO conditions (
            ticker, opinion_score, overextension, momentum_state,
            volatility_percentile, price_deviation, volume_surge,
            price_structure, time_multiplier, session_progress, created_at
        ) VALUES (
            $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11
        )
        """,
        "SPX",
        5.0,
        0.8,
        "BearDecel",
        45,
        0.1,
        False,  # volume_surge is boolean
        "neutral",
        1.0,
        40,  # session_progress is integer
        now - timedelta(minutes=15),
    )

    return db


@pytest.fixture
async def db_with_fresh_spx(db):
    """Seed database with fresh SPX conditions."""
    await db.execute("DELETE FROM conditions")

    now = datetime.now(pytz.UTC)

    # Insert fresh SPX conditions (3 minutes ago)
    await db.execute(
        """
        INSERT INTO conditions (
            ticker, opinion_score, overextension, momentum_state,
            volatility_percentile, price_deviation, volume_surge,
            price_structure, time_multiplier, session_progress, created_at
        ) VALUES (
            $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11
        )
        """,
        "SPX",
        8.0,
        1.5,
        "BullDecel",
        70,
        0.2,
        True,  # volume_surge is boolean
        "bullish",
        1.1,
        60,  # session_progress is integer
        now - timedelta(minutes=3),
    )

    # Also insert fresh MES1 (should NOT be used when SPX is fresh)
    await db.execute(
        """
        INSERT INTO conditions (
            ticker, opinion_score, overextension, momentum_state,
            volatility_percentile, price_deviation, volume_surge,
            price_structure, time_multiplier, session_progress, created_at
        ) VALUES (
            $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11
        )
        """,
        "MES1",
        6.0,
        1.0,
        "BearAccel",
        50,
        0.1,
        True,  # volume_surge is boolean
        "neutral",
        1.0,
        50,  # session_progress is integer
        now - timedelta(minutes=1),
    )

    return db


class TestGetLatestMarketConditions:
    """Tests for ConditionsRepository.get_latest() with SPX fallback."""

    @pytest.mark.asyncio
    async def test_spx_uses_fresh_spx_conditions(self, db_with_fresh_spx):
        """When SPX has fresh conditions, use them (not MES1)."""
        repo = ConditionsRepository(db_with_fresh_spx)
        result = await repo.get_latest("SPX")

        assert result is not None
        assert result["ticker"] == "SPX"
        assert result["momentum_state"] == "BullDecel"
        assert result["opinion_score"] == 8.0

    @pytest.mark.asyncio
    async def test_spx_falls_back_to_mes1_when_stale(self, db_with_conditions):
        """When SPX conditions are stale (>10 min), fall back to MES1."""
        repo = ConditionsRepository(db_with_conditions)
        result = await repo.get_latest("SPX")

        assert result is not None
        assert result["ticker"] == "MES1"  # Fell back to MES1
        assert result["momentum_state"] == "BullAccel"
        assert result["opinion_score"] == 7.5

    @pytest.mark.asyncio
    async def test_spx_returns_none_when_both_stale(self, db):
        """When both SPX and MES1 are stale, return None."""
        await db.execute("DELETE FROM conditions")

        now = datetime.now(pytz.UTC)
        # Insert very stale conditions for both
        for ticker in ["SPX", "MES1"]:
            await db.execute(
                """
                INSERT INTO conditions (
                    ticker, opinion_score, overextension, momentum_state,
                    volatility_percentile, created_at
                ) VALUES ($1, 5.0, 1.0, 'BullDecel', 50, $2)
                """,
                ticker,
                now - timedelta(minutes=20),
            )

        repo = ConditionsRepository(db)
        result = await repo.get_latest("SPX")

        assert result is None

    @pytest.mark.asyncio
    async def test_non_spx_ticker_no_fallback(self, db_with_conditions):
        """Non-SPX tickers should not fall back to MES1."""
        # Request conditions for a different ticker that doesn't exist
        repo = ConditionsRepository(db_with_conditions)
        result = await repo.get_latest("AAPL")

        # Should not fall back to MES1
        assert result is None

    @pytest.mark.asyncio
    async def test_mes1_returns_mes1_directly(self, db_with_conditions):
        """MES1 should return MES1 conditions directly (no fallback needed)."""
        repo = ConditionsRepository(db_with_conditions)
        result = await repo.get_latest("MES1")

        assert result is not None
        assert result["ticker"] == "MES1"
        assert result["momentum_state"] == "BullAccel"

    @pytest.mark.asyncio
    async def test_custom_max_age(self, db_with_conditions):
        """Custom max_age_minutes should be respected."""
        # With 20-minute threshold, stale SPX (15 min old) should be returned
        repo = ConditionsRepository(db_with_conditions)
        result = await repo.get_latest("SPX", max_age_minutes=20)

        assert result is not None
        assert result["ticker"] == "SPX"
        assert result["momentum_state"] == "BearDecel"


class TestGetMarketConditionsAtTimestamp:
    """Tests for ConditionsRepository.get_at_time() with SPX fallback."""

    @pytest.fixture
    async def db_with_historical_conditions(self, db):
        """Seed database with historical conditions at specific times."""
        await db.execute("DELETE FROM conditions")

        now = datetime.now(pytz.UTC)
        target_time = now - timedelta(hours=1)

        # Insert SPX conditions 2 minutes before target (fresh relative to target)
        await db.execute(
            """
            INSERT INTO conditions (
                ticker, opinion_score, momentum_state,
                volatility_percentile, created_at
            ) VALUES ($1, 7.0, 'BullDecel', 55, $2)
            """,
            "SPX",
            target_time - timedelta(minutes=2),
        )

        # Insert MES1 conditions 1 minute before target
        await db.execute(
            """
            INSERT INTO conditions (
                ticker, opinion_score, momentum_state,
                volatility_percentile, created_at
            ) VALUES ($1, 6.0, 'BearDecel', 60, $2)
            """,
            "MES1",
            target_time - timedelta(minutes=1),
        )

        return db, target_time

    @pytest.mark.asyncio
    async def test_finds_conditions_at_timestamp(self, db_with_historical_conditions):
        """Should find conditions closest to and before the target timestamp."""
        db, target_time = db_with_historical_conditions

        repo = ConditionsRepository(db)
        result = await repo.get_at_time("SPX", target_time)

        assert result is not None
        assert result["ticker"] == "SPX"
        assert result["momentum_state"] == "BullDecel"

    @pytest.mark.asyncio
    async def test_spx_falls_back_to_mes1_at_timestamp(self, db):
        """When SPX has no conditions near timestamp, fall back to MES1."""
        await db.execute("DELETE FROM conditions")

        now = datetime.now(pytz.UTC)
        target_time = now - timedelta(hours=1)

        # Only insert MES1 conditions near target time
        await db.execute(
            """
            INSERT INTO conditions (
                ticker, opinion_score, momentum_state,
                volatility_percentile, created_at
            ) VALUES ($1, 6.5, 'BullAccel', 55, $2)
            """,
            "MES1",
            target_time - timedelta(minutes=5),
        )

        repo = ConditionsRepository(db)
        result = await repo.get_at_time("SPX", target_time)

        assert result is not None
        assert result["ticker"] == "MES1"
        assert result["momentum_state"] == "BullAccel"

    @pytest.mark.asyncio
    async def test_returns_none_when_no_conditions(self, db):
        """Should return None when no conditions exist for any fallback ticker."""
        await db.execute("DELETE FROM conditions")

        now = datetime.now(pytz.UTC)
        repo = ConditionsRepository(db)
        result = await repo.get_at_time("SPX", now)

        assert result is None


class TestConditionsTickerTraceability:
    """Tests that returned conditions include source ticker for traceability."""

    @pytest.mark.asyncio
    async def test_latest_includes_ticker_field(self, db_with_fresh_spx):
        """get_latest() should include ticker field."""
        repo = ConditionsRepository(db_with_fresh_spx)
        result = await repo.get_latest("SPX")

        assert "ticker" in result
        assert result["ticker"] == "SPX"

    @pytest.mark.asyncio
    async def test_fallback_includes_mes1_ticker(self, db_with_conditions):
        """When falling back to MES1, ticker field should show MES1."""
        repo = ConditionsRepository(db_with_conditions)
        result = await repo.get_latest("SPX")

        assert result["ticker"] == "MES1"

    @pytest.mark.asyncio
    async def test_at_timestamp_includes_ticker_field(self, db):
        """get_at_time() should include ticker field."""
        await db.execute("DELETE FROM conditions")

        now = datetime.now(pytz.UTC)
        await db.execute(
            """
            INSERT INTO conditions (
                ticker, opinion_score, momentum_state,
                volatility_percentile, created_at
            ) VALUES ($1, 7.0, 'BullAccel', 50, $2)
            """,
            "MES1",
            now - timedelta(minutes=5),
        )

        repo = ConditionsRepository(db)
        result = await repo.get_at_time("SPX", now)

        assert "ticker" in result
        assert result["ticker"] == "MES1"
