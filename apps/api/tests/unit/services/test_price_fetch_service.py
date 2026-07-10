"""
Tests for PriceFetchService — frame-aware price reads.

Tests use real PostgreSQL (testcontainers) with actual contract_rollovers
and prices data. No mocks — these verify the actual offset computation
that prevents frame-mismatch bugs in production.

Key scenario: prices spanning a contract rollover boundary (e.g., MNQH26 → MNQM6
with a +214.50 offset) must be correctly adjusted to the continuous frame.
"""

from datetime import date, datetime
from decimal import Decimal

import pytest
import pytz

from services.price_fetch_service import PriceFetchService, invalidate_offset_cache

PT = pytz.timezone("US/Pacific")
UTC = pytz.UTC

# Realistic rollover data matching production MNQ schedule
ROLL_H26_TO_M6 = {
    "ticker": "MNQ",
    "roll_date": date(2026, 3, 16),
    "expiration_date": date(2026, 3, 20),
    "expiry_month": "H",
    "expiry_year": 26,
    "offset_points": 214.50,
}
ROLL_Z25_TO_H26 = {
    "ticker": "MNQ",
    "roll_date": date(2025, 12, 15),
    "expiration_date": date(2025, 12, 19),
    "expiry_month": "Z",
    "expiry_year": 25,
    "offset_points": 250.75,
}
# The June-2026 roll: M6 becomes a BACK contract needing a nonzero offset, and
# IBKR tags its prices with the 1-digit localSymbol "MNQM6". This is the roll
# that exposed the 2-digit-only key bug.
ROLL_M6_TO_U6 = {
    "ticker": "MNQ",
    "roll_date": date(2026, 6, 15),
    "expiration_date": date(2026, 6, 19),
    "expiry_month": "M",
    "expiry_year": 26,
    "offset_points": 301.25,
}


async def _insert_roll(db, roll: dict) -> None:
    """Insert a contract rollover record."""
    await db.execute(
        """
        INSERT INTO contract_rollovers
            (ticker, roll_date, expiration_date, expiry_month, expiry_year, offset_points)
        VALUES ($1, $2, $3, $4, $5, $6)
        """,
        roll["ticker"],
        roll["roll_date"],
        roll["expiration_date"],
        roll["expiry_month"],
        roll["expiry_year"],
        roll["offset_points"],
    )


async def _insert_price(
    db, ticker: str, ts: datetime, price: float, contract_ticker: str | None = None
) -> None:
    """Insert a price tick."""
    await db.execute(
        """
        INSERT INTO prices (ticker, price, source, created_at, contract_ticker)
        VALUES ($1, $2, 'DATABENTO', $3, $4)
        """,
        ticker,
        price,
        ts,
        contract_ticker,
    )


async def _insert_daily_close(db, ticker: str, trading_date: date, close_price: float) -> None:
    """Insert a daily close."""
    await db.execute(
        """
        INSERT INTO daily_closes (ticker, trading_date, close_price)
        VALUES ($1, $2, $3)
        """,
        ticker,
        trading_date,
        close_price,
    )


@pytest.fixture(autouse=True)
async def _clean_state(db):
    """Remove pre-populated contract_rollovers (from migration 110) so tests control the data."""
    await db.execute("DELETE FROM contract_rollovers")
    invalidate_offset_cache()
    yield


def _make_service(db) -> PriceFetchService:
    """Create PriceFetchService with a db connection masquerading as a pool.

    The db fixture is an asyncpg.Connection (not a Pool), but PriceFetchService
    uses it identically via fetch/execute. For unit tests this works because
    we need transaction rollback isolation.
    """
    invalidate_offset_cache()
    return PriceFetchService(get_db_pool=lambda: db)


# =============================================================================
# Offset Map Computation
# =============================================================================


class TestOffsetMap:
    """Test _load_offset_map builds correct cumulative offsets from roll schedule."""

    @pytest.mark.asyncio
    async def test_single_roll(self, db):
        """One rollover: H26→M6 with +214.50. H26 gets 214.50, M6 gets 0."""
        await _insert_roll(db, ROLL_H26_TO_M6)
        svc = _make_service(db)

        offset_map = await svc._load_offset_map(db, "MNQ")

        assert offset_map["MNQH26"] == 214.50
        assert offset_map.get("MNQM6", 0.0) == 0.0

    @pytest.mark.asyncio
    async def test_cumulative_offsets(self, db):
        """Two rollovers: Z25→H26 (+250.75) then H26→M6 (+214.50).
        Z25 offset = 250.75 + 214.50 = 465.25, H26 = 214.50, M6 = 0."""
        await _insert_roll(db, ROLL_Z25_TO_H26)
        await _insert_roll(db, ROLL_H26_TO_M6)
        svc = _make_service(db)

        offset_map = await svc._load_offset_map(db, "MNQ")

        assert offset_map["MNQZ25"] == pytest.approx(465.25)
        assert offset_map["MNQH26"] == pytest.approx(214.50)
        assert offset_map.get("MNQM6", 0.0) == 0.0

    @pytest.mark.asyncio
    async def test_dual_key_one_and_two_digit_registered(self, db):
        """Each roll registers BOTH year conventions, so a lookup matches the
        IBKR 1-digit (MNQM6) or Databento 2-digit (MNQM26) contract_ticker.
        Regression for the June-2026 roll: M6 (1-digit, IBKR) became a back
        contract needing a nonzero offset, but a 2-digit-only key missed it."""
        await _insert_roll(db, ROLL_M6_TO_U6)
        svc = _make_service(db)

        offset_map = await svc._load_offset_map(db, "MNQ")

        assert offset_map["MNQM26"] == pytest.approx(301.25)  # Databento 2-digit
        assert offset_map["MNQM6"] == pytest.approx(301.25)  # IBKR 1-digit

    @pytest.mark.asyncio
    async def test_no_rolls(self, db):
        """No rollover records → empty map (all offsets 0)."""
        svc = _make_service(db)

        offset_map = await svc._load_offset_map(db, "MNQ")

        assert offset_map == {}

    @pytest.mark.asyncio
    async def test_different_ticker_isolation(self, db):
        """MNQ rolls don't affect MES offset map."""
        await _insert_roll(db, ROLL_H26_TO_M6)
        svc = _make_service(db)

        mes_map = await svc._load_offset_map(db, "MES")

        assert mes_map == {}


# =============================================================================
# Continuous Prices (the core feature)
# =============================================================================


class TestGetContinuousPrices:
    """Test get_continuous_prices applies correct offsets."""

    @pytest.mark.asyncio
    async def test_current_contract_no_offset(self, db):
        """Prices on the current contract (M6) should have offset 0."""
        await _insert_roll(db, ROLL_H26_TO_M6)
        ts = datetime(2026, 3, 20, 16, 0, 0, tzinfo=UTC)
        await _insert_price(db, "MNQ", ts, 24500.00, "MNQM6")

        svc = _make_service(db)
        prices = await svc.get_continuous_prices("MNQ", date(2026, 3, 20), "US/Pacific")

        assert len(prices) == 1
        assert prices[0][1] == pytest.approx(24500.00)

    @pytest.mark.asyncio
    async def test_prior_contract_offset_applied(self, db):
        """Prices on H26 (prior contract) should get +214.50 offset."""
        await _insert_roll(db, ROLL_H26_TO_M6)
        ts = datetime(2026, 3, 10, 16, 0, 0, tzinfo=UTC)
        await _insert_price(db, "MNQ", ts, 24000.00, "MNQH26")

        svc = _make_service(db)
        prices = await svc.get_continuous_prices("MNQ", date(2026, 3, 10), "US/Pacific")

        assert len(prices) == 1
        assert prices[0][1] == pytest.approx(24214.50)

    @pytest.mark.asyncio
    async def test_one_digit_back_contract_offset_applied(self, db):
        """IBKR-sourced 1-digit back contract (MNQM6 after the June roll) must
        get its offset. THE production bug: before the dual-key fix the offset
        map keyed only 'MNQM26', so a 'MNQM6'-tagged price resolved to 0 and
        every pre-roll continuous price came out ~301pt too low."""
        await _insert_roll(db, ROLL_M6_TO_U6)
        ts = datetime(2026, 3, 10, 16, 0, 0, tzinfo=UTC)
        await _insert_price(db, "MNQ", ts, 24000.00, "MNQM6")  # 1-digit, IBKR style

        svc = _make_service(db)
        prices = await svc.get_continuous_prices("MNQ", date(2026, 3, 10), "US/Pacific")

        assert len(prices) == 1
        assert prices[0][1] == pytest.approx(24301.25)  # 24000 + 301.25, NOT 24000

    @pytest.mark.asyncio
    async def test_two_rolls_back(self, db):
        """Prices on Z25 should get cumulative offset +465.25."""
        await _insert_roll(db, ROLL_Z25_TO_H26)
        await _insert_roll(db, ROLL_H26_TO_M6)
        ts = datetime(2025, 12, 10, 16, 0, 0, tzinfo=UTC)
        await _insert_price(db, "MNQ", ts, 23000.00, "MNQZ25")

        svc = _make_service(db)
        prices = await svc.get_continuous_prices("MNQ", date(2025, 12, 10), "US/Pacific")

        assert len(prices) == 1
        assert prices[0][1] == pytest.approx(23465.25)

    @pytest.mark.asyncio
    async def test_cross_rollover_boundary(self, db):
        """Prices spanning a roll boundary: 7-day warmup crossing H26→M6.

        This is THE key scenario — a MAC SMA exit computing from 7 days of
        prices where early days are H26 and later days are M6. All prices
        must end up in the same continuous frame.
        """
        await _insert_roll(db, ROLL_H26_TO_M6)

        # Day on H26 (March 12): raw price 24000
        pre_roll = datetime(2026, 3, 12, 16, 0, 0, tzinfo=UTC)
        await _insert_price(db, "MNQ", pre_roll, 24000.00, "MNQH26")

        # Day on M6 (March 18): raw price 24300
        post_roll = datetime(2026, 3, 18, 16, 0, 0, tzinfo=UTC)
        await _insert_price(db, "MNQ", post_roll, 24300.00, "MNQM6")

        svc = _make_service(db)
        # Request March 18 with 7 warmup days (covers March 11-18)
        prices = await svc.get_continuous_prices(
            "MNQ", date(2026, 3, 18), "US/Pacific", warmup_days=7
        )

        assert len(prices) == 2
        # H26 price: 24000 + 214.50 = 24214.50
        assert prices[0][1] == pytest.approx(24214.50)
        # M6 price: 24300 + 0 = 24300.00
        assert prices[1][1] == pytest.approx(24300.00)

    @pytest.mark.asyncio
    async def test_null_contract_ticker_gets_zero_offset(self, db):
        """Prices with NULL contract_ticker (old data) get offset 0."""
        await _insert_roll(db, ROLL_H26_TO_M6)
        ts = datetime(2026, 3, 10, 16, 0, 0, tzinfo=UTC)
        await _insert_price(db, "MNQ", ts, 24000.00, None)

        svc = _make_service(db)
        prices = await svc.get_continuous_prices("MNQ", date(2026, 3, 10), "US/Pacific")

        assert len(prices) == 1
        # No contract_ticker → offset 0 (treated as current contract)
        assert prices[0][1] == pytest.approx(24000.00)

    @pytest.mark.asyncio
    async def test_no_rolls_prices_unchanged(self, db):
        """Without any roll records, prices pass through unchanged."""
        ts = datetime(2026, 3, 10, 16, 0, 0, tzinfo=UTC)
        await _insert_price(db, "MNQ", ts, 24000.00, "MNQM6")

        svc = _make_service(db)
        prices = await svc.get_continuous_prices("MNQ", date(2026, 3, 10), "US/Pacific")

        assert len(prices) == 1
        assert prices[0][1] == pytest.approx(24000.00)


# =============================================================================
# Contract Prices (raw, no adjustment)
# =============================================================================


class TestGetContinuousPricesFrom:
    """The open-ended replay used by zone-health and gap-fill backfill post-steps.

    _backfill_zone_health used to read raw contract prices straight from the repo and
    test them against TV back-adjusted zone boundaries. A replay window spanning the
    June 2026 roll is off by 301.25 MNQ points — enough to kill every healthy zone.
    """

    @pytest.mark.asyncio
    async def test_applies_each_ticks_own_contract_offset(self, db):
        await _insert_roll(db, ROLL_M6_TO_U6)
        pre_roll = datetime(2026, 6, 10, 17, 0, tzinfo=UTC)
        post_roll = datetime(2026, 6, 20, 17, 0, tzinfo=UTC)
        await _insert_price(db, "MNQ", pre_roll, 20000.0, "MNQM6")
        await _insert_price(db, "MNQ", post_roll, 20000.0, "MNQU6")

        prices = await _make_service(db).get_continuous_prices_from(
            "MNQ", datetime(2026, 6, 1, tzinfo=UTC)
        )

        by_ts = dict(prices)
        assert by_ts[pre_roll] == 20000.0 + 301.25, "back contract is lifted into the TV frame"
        assert by_ts[post_roll] == 20000.0, "front contract is already the TV frame"

    @pytest.mark.asyncio
    async def test_unknown_contract_falls_back_to_zero_offset(self, db):
        """DATABENTO rows carry no contract_ticker; they must pass through, not vanish."""
        ts = datetime(2026, 6, 20, 17, 0, tzinfo=UTC)
        await _insert_price(db, "MNQ", ts, 20000.0, None)

        prices = await _make_service(db).get_continuous_prices_from(
            "MNQ", datetime(2026, 6, 1, tzinfo=UTC)
        )

        assert prices == [(ts, 20000.0)]

    @pytest.mark.asyncio
    async def test_excludes_ticks_before_start(self, db):
        await _insert_price(db, "MNQ", datetime(2026, 6, 1, tzinfo=UTC), 19000.0, "MNQU6")
        await _insert_price(db, "MNQ", datetime(2026, 6, 20, tzinfo=UTC), 20000.0, "MNQU6")

        prices = await _make_service(db).get_continuous_prices_from(
            "MNQ", datetime(2026, 6, 15, tzinfo=UTC)
        )

        assert [p for _, p in prices] == [20000.0]

    @pytest.mark.asyncio
    async def test_no_prices_yields_empty(self, db):
        assert (
            await _make_service(db).get_continuous_prices_from(
                "MNQ", datetime(2026, 6, 1, tzinfo=UTC)
            )
            == []
        )


class TestToContractFrame:
    """The mirror of get_continuous_prices_from: push a TV price DOWN into the raw frame.

    Used where the comparison must happen in SQL (gap-fill's first-cross-over-a-window)
    rather than by pulling every tick into Python.
    """

    @pytest.mark.asyncio
    async def test_back_contract_target_is_lowered_by_its_offset(self, db):
        await _insert_roll(db, ROLL_M6_TO_U6)
        await _insert_price(db, "MNQ", datetime(2026, 6, 10, 17, 0, tzinfo=UTC), 20000.0, "MNQM6")

        raw, contract = await _make_service(db).to_contract_frame(
            "MNQ", date(2026, 6, 10), Decimal("20301.25")
        )

        assert raw == Decimal("20301.25") - Decimal("301.25")
        assert contract == "MNQM6", "the caller pins this so the window can't straddle a roll"

    @pytest.mark.asyncio
    async def test_front_contract_target_is_unchanged(self, db):
        await _insert_roll(db, ROLL_M6_TO_U6)
        await _insert_price(db, "MNQ", datetime(2026, 6, 20, 17, 0, tzinfo=UTC), 20000.0, "MNQU6")

        raw, contract = await _make_service(db).to_contract_frame(
            "MNQ", date(2026, 6, 20), Decimal("20000")
        )

        assert raw == Decimal("20000")
        assert contract == "MNQU6"

    @pytest.mark.asyncio
    async def test_no_prices_that_day_yields_no_contract_and_no_shift(self, db):
        raw, contract = await _make_service(db).to_contract_frame(
            "MNQ", date(2026, 6, 20), Decimal("20000")
        )
        assert (raw, contract) == (Decimal("20000"), None)


class TestGetContractPrices:
    """Test get_contract_prices returns raw prices without offset."""

    @pytest.mark.asyncio
    async def test_returns_raw_price(self, db):
        """Even with rolls defined, contract prices are NOT adjusted."""
        await _insert_roll(db, ROLL_H26_TO_M6)
        ts = datetime(2026, 3, 10, 16, 0, 0, tzinfo=UTC)
        await _insert_price(db, "MNQ", ts, 24000.00, "MNQH26")

        svc = _make_service(db)
        prices = await svc.get_contract_prices("MNQ", date(2026, 3, 10), "US/Pacific")

        assert len(prices) == 1
        assert prices[0][1] == pytest.approx(24000.00)  # NOT 24214.50


# =============================================================================
# Price Offset Lookup
# =============================================================================


class TestGetPriceOffset:
    """Test get_price_offset returns correct cumulative offset for a date."""

    @pytest.mark.asyncio
    async def test_offset_for_old_contract_date(self, db):
        """Date with H26 prices → offset 214.50."""
        await _insert_roll(db, ROLL_H26_TO_M6)
        ts = datetime(2026, 3, 10, 16, 0, 0, tzinfo=UTC)
        await _insert_price(db, "MNQ", ts, 24000.00, "MNQH26")

        svc = _make_service(db)
        offset = await svc.get_price_offset("MNQ", date(2026, 3, 10))

        assert offset == pytest.approx(214.50)

    @pytest.mark.asyncio
    async def test_offset_for_current_contract_date(self, db):
        """Date with M6 prices → offset 0."""
        await _insert_roll(db, ROLL_H26_TO_M6)
        ts = datetime(2026, 3, 20, 16, 0, 0, tzinfo=UTC)
        await _insert_price(db, "MNQ", ts, 24500.00, "MNQM6")

        svc = _make_service(db)
        offset = await svc.get_price_offset("MNQ", date(2026, 3, 20))

        assert offset == pytest.approx(0.0)

    @pytest.mark.asyncio
    async def test_offset_no_prices(self, db):
        """Date with no prices → offset 0."""
        svc = _make_service(db)
        offset = await svc.get_price_offset("MNQ", date(2026, 3, 10))

        assert offset == 0.0


# =============================================================================
# Daily Closes
# =============================================================================


class TestGetContinuousDailyCloses:
    """Test get_continuous_daily_closes with date-based contract inference."""

    @pytest.mark.asyncio
    async def test_daily_closes_across_roll(self, db):
        """Daily closes spanning a roll boundary get correct offsets.

        daily_closes table has no contract_ticker, so the service infers
        the contract from the roll schedule's expiration_date boundaries.
        """
        await _insert_roll(db, ROLL_H26_TO_M6)

        # Close on March 14 (H26 era, before expiration March 20)
        await _insert_daily_close(db, "MNQ", date(2026, 3, 14), 24100.00)
        # Close on March 23 (M6 era, after H26 expiration)
        await _insert_daily_close(db, "MNQ", date(2026, 3, 23), 24400.00)

        svc = _make_service(db)
        closes = await svc.get_continuous_daily_closes("MNQ", date(2026, 3, 23), lookback_days=10)

        assert len(closes) == 2
        # March 14 is before H26 expiration (March 20) → H26 contract → +214.50
        assert closes[0] == (date(2026, 3, 14), pytest.approx(24314.50))
        # March 23 is after H26 expiration → current contract (M6) → +0
        assert closes[1] == (date(2026, 3, 23), pytest.approx(24400.00))


# =============================================================================
# Cache Invalidation
# =============================================================================


class TestCacheInvalidation:
    """Test that cache invalidation forces fresh offset computation."""

    @pytest.mark.asyncio
    async def test_invalidation_picks_up_new_roll(self, db):
        """After cache invalidation, a newly inserted roll is used."""
        svc = _make_service(db)

        # First call: no rolls
        offset_map = await svc._load_offset_map(db, "MNQ")
        assert offset_map == {}

        # Insert a roll AFTER first call
        await _insert_roll(db, ROLL_H26_TO_M6)

        # Still cached (stale)
        offset_map = await svc._load_offset_map(db, "MNQ")
        assert offset_map == {}

        # Invalidate and re-fetch
        invalidate_offset_cache()
        offset_map = await svc._load_offset_map(db, "MNQ")
        assert "MNQH26" in offset_map
        assert offset_map["MNQH26"] == pytest.approx(214.50)
