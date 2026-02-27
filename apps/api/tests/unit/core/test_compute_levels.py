"""
Unit tests for compute_ma_levels_for_date.

Verifies that the levels API computation returns both MAs and VWAPs
when price+volume data exists, and gracefully degrades (MAs only)
when volume data is missing.
"""

from datetime import date, datetime, timezone

import pytest

from context.time import compute_ma_levels_for_date


# Test date: a Wednesday so weekly VWAP has an anchor
TEST_DATE = date(2025, 1, 15)


def _utc(hour: int, minute: int) -> datetime:
    """Create a UTC datetime on TEST_DATE."""
    return datetime(2025, 1, 15, hour, minute, tzinfo=timezone.utc)


# UTC timestamps for 2025-01-15 market hours (14:30-21:00 UTC = 6:30 AM-1:00 PM PT)
# 5-minute intervals to build enough candles for MAs
_BASE_PRICES: list[tuple[datetime, float]] = [
    (_utc(14, 30), 6000.00),
    (_utc(14, 35), 6002.00),
    (_utc(14, 40), 6001.50),
    (_utc(14, 45), 6003.00),
    (_utc(14, 50), 6005.00),
    (_utc(14, 55), 6004.50),
    (_utc(15, 0), 6006.00),
    (_utc(15, 5), 6007.50),
    (_utc(15, 10), 6005.00),
    (_utc(15, 15), 6008.00),
    (_utc(15, 20), 6010.00),
    (_utc(15, 25), 6009.00),
    (_utc(15, 30), 6007.00),
    (_utc(15, 35), 6011.00),
    (_utc(15, 40), 6012.00),
    (_utc(15, 45), 6010.50),
    (_utc(15, 50), 6013.00),
    (_utc(15, 55), 6014.00),
    (_utc(16, 0), 6012.50),
    (_utc(16, 5), 6015.00),
]


async def _insert_prices(db, *, with_volume: bool):
    """Insert test price data, optionally with volume."""
    for ts, price in _BASE_PRICES:
        volume = 150 if with_volume else None
        await db.execute(
            """
            INSERT INTO prices (ticker, price, source, created_at, volume)
            VALUES ('MES', $1, 'IBKR', $2, $3)
            """,
            price,
            ts,
            volume,
        )


class TestComputeMaLevelsForDate:
    """Tests for compute_ma_levels_for_date function."""

    @pytest.mark.asyncio
    async def test_returns_intraday_mas_with_price_data(self, db):
        """Intraday MAs (5m8EMA, 1m50SMA, etc.) should compute from price data."""
        await _insert_prices(db, with_volume=False)

        results = await compute_ma_levels_for_date(db, "MES", TEST_DATE)

        names = {r["name"] for r in results}
        # At minimum, short-period intraday MAs should compute with 20 price points
        assert "5m8EMA" in names, f"5m8EMA missing from computed levels: {names}"

    @pytest.mark.asyncio
    async def test_returns_vwaps_when_volume_present(self, db):
        """VWAPs should compute when price data includes volume > 0."""
        await _insert_prices(db, with_volume=True)

        results = await compute_ma_levels_for_date(db, "MES", TEST_DATE)

        names = {r["name"] for r in results}
        # Daily VWAP should always compute when volume data exists
        assert "rvw_d" in names, f"Daily VWAP (rvw_d) missing from: {names}"

    @pytest.mark.asyncio
    async def test_no_vwaps_without_volume(self, db):
        """VWAPs should NOT appear when prices have no volume data."""
        await _insert_prices(db, with_volume=False)

        results = await compute_ma_levels_for_date(db, "MES", TEST_DATE)

        vwap_names = {"rvw_d", "rvw_dalt", "rvw_w", "2dvw"}
        computed_names = {r["name"] for r in results}
        computed_vwaps = vwap_names & computed_names
        assert len(computed_vwaps) == 0, f"VWAPs computed without volume data: {computed_vwaps}"

    @pytest.mark.asyncio
    async def test_vwap_levels_have_correct_source(self, db):
        """VWAP levels should have source 'RVW' or '2DVW'."""
        await _insert_prices(db, with_volume=True)

        results = await compute_ma_levels_for_date(db, "MES", TEST_DATE)

        for level in results:
            if level["name"] in {"rvw_d", "rvw_dalt", "rvw_w"}:
                assert level["source"] == "RVW", (
                    f"{level['name']} has source {level['source']}, expected 'RVW'"
                )
            elif level["name"] == "2dvw":
                assert level["source"] == "2DVW", (
                    f"2dvw has source {level['source']}, expected '2DVW'"
                )

    @pytest.mark.asyncio
    async def test_ma_levels_have_correct_source(self, db):
        """MA levels should have source 'MA'."""
        await _insert_prices(db, with_volume=False)

        results = await compute_ma_levels_for_date(db, "MES", TEST_DATE)

        for level in results:
            if level["name"].endswith("EMA") or level["name"].endswith("SMA"):
                assert level["source"] == "MA", (
                    f"{level['name']} has source {level['source']}, expected 'MA'"
                )

    @pytest.mark.asyncio
    async def test_all_levels_have_required_fields(self, db):
        """Every computed level must have name, display_name, price, source, timestamp."""
        await _insert_prices(db, with_volume=True)

        results = await compute_ma_levels_for_date(db, "MES", TEST_DATE)

        assert len(results) > 0, "No levels computed at all"
        required_fields = {"name", "display_name", "price", "source", "timestamp"}
        for level in results:
            missing = required_fields - set(level.keys())
            assert not missing, f"Level {level.get('name')} missing fields: {missing}"

    @pytest.mark.asyncio
    async def test_returns_empty_for_no_price_data(self, db):
        """Should return empty list when no price data exists."""
        results = await compute_ma_levels_for_date(db, "MES", TEST_DATE)

        assert results == []
