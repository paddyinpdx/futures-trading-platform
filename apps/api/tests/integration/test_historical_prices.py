"""
Integration tests for historical prices service.

Tests against the test database with seed data.
"""

from datetime import date

import pytest

from services.historical_prices import (
    check_price_availability,
    get_historical_prices,
)


class TestHistoricalPricesIntegration:
    """Integration tests using test database."""

    @pytest.mark.asyncio
    async def test_check_availability_with_sparse_data(self, db_with_sample_data):
        """
        check_price_availability should report gaps when data is sparse.

        Test seed has ~5 minute intervals, so most 5-second buckets will be gaps.
        """
        # Test seed has MES1 data for 2025-01-15
        result = await check_price_availability(
            db_pool=db_with_sample_data,
            ticker="MES1",
            target_date=date(2025, 1, 15),
        )

        assert result.ticker == "MES1"
        assert result.date == date(2025, 1, 15)
        assert result.expected_count == 4680  # 6.5 hours at 5-second intervals

        # Should have found SOME data (the sparse seed data)
        assert result.actual_count > 0, "Should find some price data in seed"

        # But should NOT be complete (seed data is sparse)
        assert result.actual_count < result.expected_count
        assert result.gap_count > 0
        assert not result.is_complete

    @pytest.mark.asyncio
    async def test_check_availability_no_data(self, db_with_sample_data):
        """
        check_price_availability should report all gaps when no data exists.
        """
        # No data exists for this ticker/date combo
        result = await check_price_availability(
            db_pool=db_with_sample_data,
            ticker="NONEXISTENT",
            target_date=date(2025, 1, 15),
        )

        assert result.ticker == "NONEXISTENT"
        assert result.actual_count == 0
        assert result.gap_count == result.expected_count
        assert not result.is_complete

    @pytest.mark.asyncio
    async def test_get_historical_prices_returns_data(self, db_with_sample_data):
        """
        get_historical_prices should return available prices from DB.
        """
        result = await get_historical_prices(
            db_pool=db_with_sample_data,
            ticker="MES1",
            target_date=date(2025, 1, 15),
        )

        assert result.ticker == "MES1"
        assert len(result.prices) > 0, "Should return price tuples"

        # Each price should be (timestamp, price) tuple
        for ts, price in result.prices:
            assert ts is not None
            assert price > 0

    @pytest.mark.asyncio
    async def test_source_breakdown_tracks_db_prices(self, db_with_sample_data):
        """
        source_breakdown should show how many prices came from DB.
        """
        result = await get_historical_prices(
            db_pool=db_with_sample_data,
            ticker="MES1",
            target_date=date(2025, 1, 15),
        )

        # Source breakdown should include DB count
        assert "DB" in result.source_breakdown
        assert result.source_breakdown["DB"] > 0

    @pytest.mark.asyncio
    async def test_coverage_percentage_calculated(self, db_with_sample_data):
        """
        coverage_pct should reflect actual/expected ratio.
        """
        result = await check_price_availability(
            db_pool=db_with_sample_data,
            ticker="MES1",
            target_date=date(2025, 1, 15),
        )

        # Should be very low since seed data is sparse (5-minute intervals)
        # Expected: 4680 points, Actual: maybe 20-30 points
        assert result.coverage_pct < 5.0  # Less than 5% coverage expected
        assert result.coverage_pct > 0.0  # But some coverage


class TestGapReporting:
    """Tests for gap reporting accuracy."""

    @pytest.mark.asyncio
    async def test_gaps_are_contiguous_ranges(self, db_with_sample_data):
        """
        Gaps should be reported as contiguous ranges, not individual points.
        """
        result = await check_price_availability(
            db_pool=db_with_sample_data,
            ticker="MES1",
            target_date=date(2025, 1, 15),
        )

        # With sparse 5-minute data, we should have fewer gaps than missing points
        # (gaps are merged into ranges)
        if result.gaps:
            total_missing_in_gaps = sum(g.missing_points for g in result.gaps)
            assert total_missing_in_gaps == result.gap_count

            # Each gap should have start <= end
            for gap in result.gaps:
                assert gap.start <= gap.end
                assert gap.missing_points > 0
