"""
Unit tests for OptionPricingService.

Tests use a real PostgreSQL database via testcontainers,
with each test isolated via transaction rollback.
"""

from datetime import datetime, time
from decimal import Decimal
from unittest.mock import Mock

import pytest
import pytz

# Skip if pydantic not installed (required by services via schemas)
pydantic = pytest.importorskip("pydantic", reason="pydantic required for option_pricing tests")

from services.option_pricing import OptionPricingService


class TestCalcIntrinsic:
    """Tests for calc_intrinsic method."""

    def test_call_itm(self):
        """ITM call has positive intrinsic value."""
        service = OptionPricingService(db_pool=None)

        result = service.calc_intrinsic(
            underlying=Decimal("6050"), strike=Decimal("6000"), option_type="call"
        )

        assert result == Decimal("50")

    def test_call_otm(self):
        """OTM call has zero intrinsic value."""
        service = OptionPricingService(db_pool=None)

        result = service.calc_intrinsic(
            underlying=Decimal("5950"), strike=Decimal("6000"), option_type="call"
        )

        assert result == Decimal("0")

    def test_call_atm(self):
        """ATM call has zero intrinsic value."""
        service = OptionPricingService(db_pool=None)

        result = service.calc_intrinsic(
            underlying=Decimal("6000"), strike=Decimal("6000"), option_type="call"
        )

        assert result == Decimal("0")

    def test_put_itm(self):
        """ITM put has positive intrinsic value."""
        service = OptionPricingService(db_pool=None)

        result = service.calc_intrinsic(
            underlying=Decimal("5950"), strike=Decimal("6000"), option_type="put"
        )

        assert result == Decimal("50")

    def test_put_otm(self):
        """OTM put has zero intrinsic value."""
        service = OptionPricingService(db_pool=None)

        result = service.calc_intrinsic(
            underlying=Decimal("6050"), strike=Decimal("6000"), option_type="put"
        )

        assert result == Decimal("0")

    def test_accepts_string_inputs(self):
        """Should accept string/float inputs and convert to Decimal."""
        service = OptionPricingService(db_pool=None)

        result = service.calc_intrinsic(underlying="6050.50", strike="6000", option_type="CALL")

        assert result == Decimal("50.50")


class TestGetHistoricalQuote:
    """Tests for get_historical_quote method."""

    @pytest.mark.asyncio
    async def test_returns_quote_when_data_exists(self, db):
        """Should return quote from option_quotes table."""
        service = OptionPricingService(db_pool=db)

        # Insert test option quote
        timestamp = datetime.now(pytz.UTC)
        await db.execute(
            """
            INSERT INTO option_quotes (
                quote_time, option_type, strike, underlying_price,
                bid, ask, mid, delta, gamma, iv
            )
            VALUES ($1, 'c', 6000.00, 6005.00, 3.40, 3.60, 3.50, 0.52, 0.015, 0.25)
        """,
            timestamp,
        )

        quote = await service.get_historical_quote(
            underlying=Decimal("6005"),
            strike=Decimal("6000"),
            option_type="call",
            timestamp=timestamp,
        )

        assert quote is not None
        assert quote.strike == Decimal("6000")
        assert quote.price == Decimal("3.50")
        assert quote.option_type == "call"

    @pytest.mark.asyncio
    async def test_returns_fallback_when_no_data(self, db):
        """Should return Black-Scholes fallback quote when no historical data exists."""
        service = OptionPricingService(db_pool=db)

        # Use a fixed morning timestamp to ensure time value calculation (not settlement)
        # The code uses timestamp.hour directly, so 10:00 ensures minutes_to_expiry > 1
        timestamp = datetime.now(pytz.UTC).replace(hour=10, minute=0, second=0)

        quote = await service.get_historical_quote(
            underlying=Decimal("6050"),
            strike=Decimal("6000"),
            option_type="call",
            timestamp=timestamp,
        )

        # Should return Black-Scholes calculated fallback (includes time value)
        assert quote is not None
        assert quote.source == "calculated"
        assert quote.intrinsic == Decimal("50")  # ITM by 50 points
        # Price includes time value, so it's greater than intrinsic
        assert quote.price >= quote.intrinsic
        assert quote.extrinsic >= Decimal("0")

    @pytest.mark.asyncio
    async def test_uses_mid_price_when_available(self, db):
        """Should prefer mid price over bid/ask average."""
        service = OptionPricingService(db_pool=db)

        timestamp = datetime.now(pytz.UTC)
        await db.execute(
            """
            INSERT INTO option_quotes (
                quote_time, option_type, strike, underlying_price,
                bid, ask, mid, delta
            )
            VALUES ($1, 'c', 6000.00, 6005.00, 3.00, 4.00, 3.50, 0.50)
        """,
            timestamp,
        )

        quote = await service.get_historical_quote(
            underlying=Decimal("6005"),
            strike=Decimal("6000"),
            option_type="call",
            timestamp=timestamp,
        )

        assert quote.price == Decimal("3.50")  # mid, not (3+4)/2

    @pytest.mark.asyncio
    async def test_uses_bid_ask_average_when_no_mid(self, db):
        """Should use bid/ask average when mid is null."""
        service = OptionPricingService(db_pool=db)

        timestamp = datetime.now(pytz.UTC)
        await db.execute(
            """
            INSERT INTO option_quotes (
                quote_time, option_type, strike, underlying_price,
                bid, ask, mid, delta
            )
            VALUES ($1, 'c', 6000.00, 6005.00, 3.00, 4.00, NULL, 0.50)
        """,
            timestamp,
        )

        quote = await service.get_historical_quote(
            underlying=Decimal("6005"),
            strike=Decimal("6000"),
            option_type="call",
            timestamp=timestamp,
        )

        assert quote.price == Decimal("3.50")  # (3+4)/2


class TestGetOptionQuote:
    """Tests for get_option_quote method."""

    @pytest.mark.asyncio
    async def test_uses_historical_when_simulation_timestamp_provided(self, db):
        """Should use historical data when simulation_timestamp is provided."""
        service = OptionPricingService(db_pool=db)

        timestamp = datetime.now(pytz.UTC)
        await db.execute(
            """
            INSERT INTO option_quotes (
                quote_time, option_type, strike, underlying_price,
                bid, ask, mid, delta
            )
            VALUES ($1, 'c', 6000.00, 6005.00, 3.40, 3.60, 3.50, 0.52)
        """,
            timestamp,
        )

        quote = await service.get_option_quote(
            underlying=Decimal("6005"),
            strike=Decimal("6000"),
            option_type="call",
            current_time=time(10, 30),
            simulation_timestamp=timestamp,
        )

        assert quote.price == Decimal("3.50")

    @pytest.mark.asyncio
    async def test_uses_live_when_schwab_client_provided(self, db):
        """Should use live quote when schwab_client is provided."""
        service = OptionPricingService(db_pool=db)

        # Create mock Schwab client
        mock_client = Mock()
        mock_quote = Mock()
        mock_quote.mid = 3.75
        mock_quote.delta = 0.52
        mock_quote.gamma = 0.015
        mock_quote.iv = 0.25
        mock_client.get_option_quote.return_value = mock_quote

        quote = await service.get_option_quote(
            underlying=Decimal("6005"),
            strike=Decimal("6000"),
            option_type="call",
            current_time=time(10, 30),
            option_symbol="SPX_12345C6000",
            schwab_client=mock_client,
        )

        assert quote.price == Decimal("3.75")
        mock_client.get_option_quote.assert_called_once_with("SPX_12345C6000")

    @pytest.mark.asyncio
    async def test_raises_error_when_no_data_source(self, db):
        """Should raise ValueError when no data source available."""
        service = OptionPricingService(db_pool=db)

        with pytest.raises(ValueError, match="No price data available"):
            await service.get_option_quote(
                underlying=Decimal("6005"),
                strike=Decimal("6000"),
                option_type="call",
                current_time=time(10, 30),
            )


class TestGetAtmQuote:
    """Tests for get_atm_quote method."""

    @pytest.mark.asyncio
    async def test_returns_historical_atm_quote(self, db):
        """Should return ATM quote from historical data."""
        service = OptionPricingService(db_pool=db)

        timestamp = datetime.now(pytz.UTC)
        # Insert ATM quote at strike 6005 (ATM for underlying 6005)
        # ATM strike is calculated as nearest 5-point increment
        await db.execute(
            """
            INSERT INTO option_quotes (
                quote_time, option_type, strike, underlying_price,
                bid, ask, mid, delta, gamma, iv
            )
            VALUES ($1, 'c', 6005.00, 6005.00, 4.00, 4.20, 4.10, 0.50, 0.02, 0.28)
        """,
            timestamp,
        )

        quote, symbol = await service.get_atm_quote(
            underlying=Decimal("6005"),
            direction="bullish",
            current_time=time(10, 30),
            simulation_timestamp=timestamp,
        )

        assert quote is not None
        assert symbol is None  # Historical doesn't have symbol
        assert quote.option_type == "call"
        assert abs(float(quote.delta) - 0.50) < 0.01

    @pytest.mark.asyncio
    async def test_returns_live_atm_quote(self, db):
        """Should return ATM quote from live Schwab client."""
        service = OptionPricingService(db_pool=db)

        # Create mock Schwab client
        mock_client = Mock()
        mock_quote = Mock()
        mock_quote.mid = 4.25
        mock_quote.strike = 6000
        mock_quote.option_type = "CALL"
        mock_quote.delta = 0.50
        mock_quote.gamma = 0.02
        mock_quote.iv = 0.28
        mock_client.get_option_by_delta.return_value = ("SPX_12345C6000", mock_quote)

        quote, symbol = await service.get_atm_quote(
            underlying=Decimal("6005"),
            direction="bullish",
            current_time=time(10, 30),
            schwab_client=mock_client,
        )

        assert quote is not None
        assert symbol == "SPX_12345C6000"
        assert quote.price == Decimal("4.25")
        mock_client.get_option_by_delta.assert_called_once()

    @pytest.mark.asyncio
    async def test_raises_error_when_no_data_source(self, db):
        """Should raise ValueError when no data source available."""
        service = OptionPricingService(db_pool=db)

        with pytest.raises(ValueError, match="No ATM quote available"):
            await service.get_atm_quote(
                underlying=Decimal("6005"), direction="bullish", current_time=time(10, 30)
            )


class TestSettlementPricing:
    """Tests for settlement (expiry) pricing behavior."""

    @pytest.mark.asyncio
    async def test_returns_intrinsic_only_at_settlement(self, db):
        """At settlement, should return intrinsic value only - no time value."""
        service = OptionPricingService(db_pool=db)

        # Create timestamp at exactly 1:00 PM PT (settlement time)
        tz = pytz.timezone("America/Los_Angeles")
        settlement_time = tz.localize(datetime(2026, 1, 5, 13, 0, 0))

        # ITM call: underlying 6050, strike 6000 = $50 intrinsic
        quote = await service.get_historical_quote(
            underlying=Decimal("6050"),
            strike=Decimal("6000"),
            option_type="call",
            timestamp=settlement_time,
        )

        assert quote.price == Decimal("50")  # Intrinsic only
        assert quote.intrinsic == Decimal("50")
        assert quote.extrinsic == Decimal("0")  # No time value at expiry
        assert quote.source == "settlement"

    @pytest.mark.asyncio
    async def test_otm_option_worth_minimum_at_settlement(self, db):
        """OTM option at settlement should be worth minimum price."""
        service = OptionPricingService(db_pool=db)

        tz = pytz.timezone("America/Los_Angeles")
        settlement_time = tz.localize(datetime(2026, 1, 5, 13, 0, 0))

        # OTM call: underlying 5950, strike 6000 = $0 intrinsic
        quote = await service.get_historical_quote(
            underlying=Decimal("5950"),
            strike=Decimal("6000"),
            option_type="call",
            timestamp=settlement_time,
        )

        assert quote.price == Decimal("0.01")  # Minimum price
        assert quote.intrinsic == Decimal("0")
        assert quote.extrinsic == Decimal("0")
        assert quote.source == "settlement"

    @pytest.mark.asyncio
    async def test_itm_put_at_settlement(self, db):
        """ITM put at settlement should return intrinsic value."""
        service = OptionPricingService(db_pool=db)

        tz = pytz.timezone("America/Los_Angeles")
        settlement_time = tz.localize(datetime(2026, 1, 5, 13, 0, 0))

        # ITM put: underlying 5950, strike 6000 = $50 intrinsic
        quote = await service.get_historical_quote(
            underlying=Decimal("5950"),
            strike=Decimal("6000"),
            option_type="put",
            timestamp=settlement_time,
        )

        assert quote.price == Decimal("50")
        assert quote.intrinsic == Decimal("50")
        assert quote.source == "settlement"

    @pytest.mark.asyncio
    async def test_delta_is_binary_at_settlement(self, db):
        """Delta should be 1.0 for ITM, 0.0 for OTM at settlement."""
        service = OptionPricingService(db_pool=db)

        tz = pytz.timezone("America/Los_Angeles")
        settlement_time = tz.localize(datetime(2026, 1, 5, 13, 0, 0))

        # ITM call
        itm_quote = await service.get_historical_quote(
            underlying=Decimal("6050"),
            strike=Decimal("6000"),
            option_type="call",
            timestamp=settlement_time,
        )
        assert itm_quote.delta == Decimal("1.0")

        # OTM call
        otm_quote = await service.get_historical_quote(
            underlying=Decimal("5950"),
            strike=Decimal("6000"),
            option_type="call",
            timestamp=settlement_time,
        )
        assert otm_quote.delta == Decimal("0.0")


class TestIsUsingLiveData:
    """Tests for is_using_live_data method."""

    def test_returns_true_when_clients_exist(self):
        """Should return True when schwab_clients is not empty."""
        mock_client = Mock()
        service = OptionPricingService(db_pool=None, schwab_clients={"account1": mock_client})

        assert service.is_using_live_data() is True

    def test_returns_false_when_no_clients(self):
        """Should return False when schwab_clients is empty."""
        service = OptionPricingService(db_pool=None, schwab_clients={})

        assert service.is_using_live_data() is False

    def test_returns_false_when_clients_none(self):
        """Should return False when schwab_clients is None."""
        service = OptionPricingService(db_pool=None, schwab_clients=None)

        assert service.is_using_live_data() is False
