"""
Unit tests for ZoneRepository.

Tests use a real PostgreSQL database via testcontainers,
with each test isolated via transaction rollback.
"""

import pytest

from repositories.zones import ZoneRepository


class TestGetCurrentZones:
    """Tests for get_current_zones method."""

    @pytest.mark.asyncio
    async def test_returns_active_zones(self, db_with_sample_data):
        """Should return zones that haven't been invalidated."""
        repo = ZoneRepository(db_with_sample_data)

        zones = await repo.get_current_zones("SPX")

        # Should have 5 zones (none invalidated)
        # BullFVG, BearFVG, OldZone, HistoricalDemand, HistoricalSupply
        assert len(zones) == 5

    @pytest.mark.asyncio
    async def test_excludes_invalidated_zones(self, db_with_sample_data):
        """Should not return zones that have been invalidated."""
        repo = ZoneRepository(db_with_sample_data)

        # Invalidate one zone
        await db_with_sample_data.execute("""
            UPDATE zones SET invalidated_at = NOW()
            WHERE name = 'BullFVG' AND ticker = 'SPX'
        """)

        zones = await repo.get_current_zones("SPX")

        zone_types = [z["zone_type"] for z in zones]
        assert "BullFVG" not in zone_types
        # 5 zones - 1 invalidated = 4 remaining
        assert len(zones) == 4

    @pytest.mark.asyncio
    async def test_filters_by_ticker(self, db_with_sample_data):
        """Should only return zones for the specified ticker."""
        repo = ZoneRepository(db_with_sample_data)

        # Insert a zone for SPY
        await db_with_sample_data.execute("""
            INSERT INTO zones (ticker, name, top_price, bottom_price, created_at)
            VALUES ('SPY', 'BullFVG', 605.00, 604.50, NOW())
        """)

        spy_zones = await repo.get_current_zones("SPY")

        assert len(spy_zones) == 1
        assert float(spy_zones[0]["top"]) == 605.00

    @pytest.mark.asyncio
    async def test_returns_empty_for_unknown_ticker(self, db):
        """Should return empty list for ticker with no zones."""
        repo = ZoneRepository(db)

        zones = await repo.get_current_zones("FAKE")

        assert zones == []

    @pytest.mark.asyncio
    async def test_normalizes_ticker_with_bang(self, db_with_sample_data):
        """Should strip '!' from ticker for lookup."""
        repo = ZoneRepository(db_with_sample_data)

        # Insert a zone with normalized ticker
        await db_with_sample_data.execute("""
            INSERT INTO zones (ticker, name, top_price, bottom_price, created_at)
            VALUES ('MES1', 'TestZone', 6000.00, 5995.00, NOW())
        """)

        zones = await repo.get_current_zones("MES1!")

        assert len(zones) == 1
        assert zones[0]["zone_type"] == "TestZone"


class TestGetZonesContainingPrice:
    """Tests for get_zones_containing_price method."""

    @pytest.mark.asyncio
    async def test_returns_zones_containing_price(self, db_with_sample_data):
        """Should return zones where price is between top and bottom."""
        repo = ZoneRepository(db_with_sample_data)

        # Price 6017.50 should be in BullFVG (6015-6020)
        zones = await repo.get_zones_containing_price("SPX", 6017.50)

        assert len(zones) == 1
        assert zones[0]["zone_type"] == "BullFVG"

    @pytest.mark.asyncio
    async def test_returns_empty_when_not_in_zone(self, db_with_sample_data):
        """Should return empty when price is not in any zone."""
        repo = ZoneRepository(db_with_sample_data)

        # Price 6030 is not in any zone:
        # BullFVG: 6015-6020, BearFVG: 5985-5990, OldZone: 5895-5900,
        # HistoricalDemand: 5995-6000, HistoricalSupply: 6045-6050
        zones = await repo.get_zones_containing_price("SPX", 6030.00)

        assert zones == []

    @pytest.mark.asyncio
    async def test_excludes_invalidated_zones(self, db_with_sample_data):
        """Should not return invalidated zones even if price is inside."""
        repo = ZoneRepository(db_with_sample_data)

        # Invalidate BullFVG
        await db_with_sample_data.execute("""
            UPDATE zones SET invalidated_at = NOW()
            WHERE name = 'BullFVG' AND ticker = 'SPX'
        """)

        # Price that was in BullFVG should now return empty
        zones = await repo.get_zones_containing_price("SPX", 6017.50)

        assert zones == []


class TestInvalidateZone:
    """Tests for invalidate_zone method."""

    @pytest.mark.asyncio
    async def test_invalidates_existing_zone(self, db_with_sample_data):
        """Should mark zone as invalidated and return True."""
        repo = ZoneRepository(db_with_sample_data)

        # Get a zone ID
        zone = await db_with_sample_data.fetchrow(
            "SELECT id FROM zones WHERE name = 'BullFVG' AND ticker = 'SPX'"
        )

        result = await repo.invalidate_zone(zone["id"])

        assert result is True

        # Verify it's invalidated
        updated = await db_with_sample_data.fetchrow(
            "SELECT invalidated_at FROM zones WHERE id = $1", zone["id"]
        )
        assert updated["invalidated_at"] is not None

    @pytest.mark.asyncio
    async def test_returns_false_for_nonexistent_zone(self, db):
        """Should return False when zone doesn't exist."""
        repo = ZoneRepository(db)

        result = await repo.invalidate_zone(99999)

        assert result is False
