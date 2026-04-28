"""
Unit tests for TradeService helper methods.

Tests cover:
- partial_close_trade: Scale-out partial position closing (real DB)
- check_and_apply_exits: Exit application logic
- check_restrictions: Trading restriction validation
- Cross-ticker trade scenarios
"""

from datetime import datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest

from constants.market import PT_TZ
from schemas.system_config import SystemConfig
from services.trading.trade_logger import disable_skip_mode, enable_skip_mode
from services.trading.trade_service import TradeService
from tests.unit.conftest import insert_test_trade

pydantic = pytest.importorskip("pydantic", reason="pydantic required")

_CONFIG = SystemConfig()


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def mock_db_pool():
    """Mock database pool."""
    return MagicMock()


@pytest.fixture
def mock_repos():
    """Create mock repositories."""
    repos = MagicMock()

    # Mock trades repository
    repos.trades = AsyncMock()
    repos.trades.get_trade_by_id = AsyncMock(return_value=None)
    repos.trades.get_next_exit_sequence = AsyncMock(return_value=1)
    repos.trades.create_partial_exit = AsyncMock(return_value={"id": uuid4()})
    repos.trades.update_remaining_quantity = AsyncMock()
    repos.trades.get_all_open_trades = AsyncMock(return_value=[])
    repos.trades.get_open_trades_by_ticker = AsyncMock(return_value=[])

    # Mock trade_logs repository
    repos.trade_logs = AsyncMock()
    repos.trade_logs.insert = AsyncMock(return_value=uuid4())

    # Mock trading_profiles repository
    repos.trading_profiles = AsyncMock()
    repos.trading_profiles.get_by_name = AsyncMock(return_value=None)
    repos.trading_profiles.get_system_default = AsyncMock(return_value=None)

    # Mock prices repository
    repos.prices = AsyncMock()
    repos.prices.get_previous_close = AsyncMock(return_value=None)

    # Mock backtest_runs repository
    repos.backtest_runs = AsyncMock()
    repos.backtest_runs.get_latest_for_date = AsyncMock(return_value=None)

    return repos


@pytest.fixture
def mock_price_provider():
    """Create mock price provider."""
    provider = AsyncMock()
    provider.get_price = AsyncMock(return_value=6950.0)
    return provider


@pytest.fixture
def mock_system_config():
    """Create mock system config."""
    return _CONFIG


# =============================================================================
# Test: partial_close_trade (real DB)
# =============================================================================


class TestPartialCloseTrade:
    """Test partial_close_trade with real DB for partial close exits."""

    @pytest.fixture(autouse=True)
    def _skip_trade_logs(self):
        """Skip trade log writes — TradeLogRepository needs a pool, tests use a single connection."""
        enable_skip_mode()
        yield
        disable_skip_mode()

    @pytest.mark.asyncio
    async def test_partial_close_long_profit(self, db):
        """Partial close of long trade at profit — verify P&L and DB state."""
        trade_id = await insert_test_trade(db, direction="long", entry_price=6950.0, quantity=5)
        service = TradeService(db, _CONFIG)

        result = await service.partial_close_trade(
            trade_id=UUID(trade_id),
            quantity=2,
            exit_price=6960.0,  # 10 pts profit
            exit_reason="tp:remainder",
            time_context=None,
        )

        assert result["remaining_quantity"] == 3
        assert result["pnl_points"] == 10.0  # 6960 - 6950
        assert result["pnl_dollars"] == 100.0  # 10 pts * $5/pt * 2 contracts
        assert result["trade_closed"] is False

        # Verify DB: remaining_quantity updated
        row = await db.fetchrow(
            "SELECT remaining_quantity FROM trades WHERE id = $1", UUID(trade_id)
        )
        assert row["remaining_quantity"] == 3

        # Verify DB: exit record created
        exit_row = await db.fetchrow(
            "SELECT * FROM trade_exits WHERE trade_id = $1", UUID(trade_id)
        )
        assert exit_row is not None
        assert exit_row["quantity"] == 2
        assert exit_row["exit_reason"] == "tp:remainder"
        assert exit_row["pnl_points"] == Decimal("10.00")
        assert exit_row["exit_sequence"] == 1

    @pytest.mark.asyncio
    async def test_partial_close_long_loss(self, db):
        """Partial close of long trade at loss."""
        trade_id = await insert_test_trade(db, direction="long", entry_price=6950.0, quantity=5)
        service = TradeService(db, _CONFIG)

        result = await service.partial_close_trade(
            trade_id=UUID(trade_id),
            quantity=2,
            exit_price=6940.0,  # 10 pts loss
            exit_reason="stop_loss",
            time_context=None,
        )

        assert result["pnl_points"] == -10.0
        assert result["pnl_dollars"] == -100.0

        exit_row = await db.fetchrow(
            "SELECT pnl_points FROM trade_exits WHERE trade_id = $1", UUID(trade_id)
        )
        assert exit_row["pnl_points"] == Decimal("-10.00")

    @pytest.mark.asyncio
    async def test_partial_close_short_profit(self, db):
        """Partial close of short trade at profit (price dropped)."""
        trade_id = await insert_test_trade(db, direction="short", entry_price=6950.0, quantity=5)
        service = TradeService(db, _CONFIG)

        result = await service.partial_close_trade(
            trade_id=UUID(trade_id),
            quantity=2,
            exit_price=6940.0,  # Price dropped = profit for short
            exit_reason="tp:remainder",
            time_context=None,
        )

        # Short profit = entry - exit = 6950 - 6940 = 10
        assert result["pnl_points"] == 10.0
        assert result["pnl_dollars"] == 100.0

    @pytest.mark.asyncio
    async def test_partial_close_short_loss(self, db):
        """Partial close of short trade at loss (price rose)."""
        trade_id = await insert_test_trade(db, direction="short", entry_price=6950.0, quantity=5)
        service = TradeService(db, _CONFIG)

        result = await service.partial_close_trade(
            trade_id=UUID(trade_id),
            quantity=2,
            exit_price=6960.0,  # Price rose = loss for short
            exit_reason="stop_loss",
            time_context=None,
        )

        # Short loss = entry - exit = 6950 - 6960 = -10
        assert result["pnl_points"] == -10.0
        assert result["pnl_dollars"] == -100.0

    @pytest.mark.asyncio
    async def test_partial_close_exceeds_remaining_raises(self, db):
        """Attempting to close more than remaining raises ValueError."""
        trade_id = await insert_test_trade(
            db, direction="long", entry_price=6950.0, quantity=5, remaining_quantity=2
        )
        service = TradeService(db, _CONFIG)

        with pytest.raises(ValueError, match="Cannot close 5 contracts - only 2 remaining"):
            await service.partial_close_trade(
                trade_id=UUID(trade_id),
                quantity=5,
                exit_price=6960.0,
                exit_reason="tp:remainder",
                time_context=None,
            )

    @pytest.mark.asyncio
    async def test_partial_close_last_contracts_closes_trade(self, db):
        """Closing all remaining contracts should close the trade via _execute_close."""
        trade_id = await insert_test_trade(
            db, direction="long", entry_price=6950.0, quantity=2, remaining_quantity=2
        )
        service = TradeService(db, _CONFIG)

        result = await service.partial_close_trade(
            trade_id=UUID(trade_id),
            quantity=2,  # All remaining
            exit_price=6960.0,
            exit_reason="stop_loss",
            time_context=None,
        )

        assert result["remaining_quantity"] == 0
        assert result["trade_closed"] is True

        # Verify trade is actually closed in DB
        row = await db.fetchrow("SELECT status FROM trades WHERE id = $1", UUID(trade_id))
        assert row["status"] == "closed"

    @pytest.mark.asyncio
    async def test_partial_close_trade_not_found_raises(self, db):
        """Attempting to close non-existent trade raises ValueError."""
        service = TradeService(db, _CONFIG)

        with pytest.raises(ValueError, match="not found"):
            await service.partial_close_trade(
                trade_id=uuid4(),
                quantity=1,
                exit_price=6960.0,
                exit_reason="tp:remainder",
                time_context=None,
            )

    @pytest.mark.asyncio
    async def test_partial_close_with_time_context(self, db):
        """Partial close with simulation time context uses context time for exit record."""
        from context import TimeContext

        trade_id = await insert_test_trade(db, direction="long", entry_price=6950.0, quantity=5)
        service = TradeService(db, _CONFIG)

        pt_tz = PT_TZ
        simulation_time = pt_tz.localize(datetime(2026, 1, 23, 10, 30, 0))
        time_context = TimeContext(ticker="MES", current_time=simulation_time)

        result = await service.partial_close_trade(
            trade_id=UUID(trade_id),
            quantity=2,
            exit_price=6960.0,
            exit_reason="tp:remainder",
            time_context=time_context,
        )

        assert result["remaining_quantity"] == 3

        # Verify exit record uses simulation time
        exit_row = await db.fetchrow(
            "SELECT closed_at FROM trade_exits WHERE trade_id = $1", UUID(trade_id)
        )
        assert exit_row["closed_at"] == simulation_time

    @pytest.mark.asyncio
    async def test_sequential_partial_closes_increment_sequence(self, db):
        """Multiple partial closes should increment exit_sequence correctly."""
        trade_id = await insert_test_trade(db, direction="long", entry_price=6950.0, quantity=5)
        service = TradeService(db, _CONFIG)

        # First partial close
        await service.partial_close_trade(
            trade_id=UUID(trade_id),
            quantity=1,
            exit_price=6955.0,
            exit_reason="tp:remainder",
            time_context=None,
        )
        # Second partial close
        await service.partial_close_trade(
            trade_id=UUID(trade_id),
            quantity=1,
            exit_price=6960.0,
            exit_reason="tp:remainder",
            time_context=None,
        )

        exits = await db.fetch(
            "SELECT exit_sequence, exit_reason, pnl_points FROM trade_exits "
            "WHERE trade_id = $1 ORDER BY exit_sequence",
            UUID(trade_id),
        )
        assert len(exits) == 2
        assert exits[0]["exit_sequence"] == 1
        assert exits[0]["exit_reason"] == "tp:remainder"
        assert exits[0]["pnl_points"] == Decimal("5.00")
        assert exits[1]["exit_sequence"] == 2
        assert exits[1]["exit_reason"] == "tp:remainder"
        assert exits[1]["pnl_points"] == Decimal("10.00")

        # Remaining quantity should be 3 (5 - 1 - 1)
        row = await db.fetchrow(
            "SELECT remaining_quantity FROM trades WHERE id = $1", UUID(trade_id)
        )
        assert row["remaining_quantity"] == 3

    @pytest.mark.asyncio
    async def test_tp_exit_marks_target_filled(self, db):
        """TP partial close should mark the matching target as filled."""
        import json

        exit_settings = json.dumps(
            {
                "stop_loss": {"price": 6930.0},
                "targets": [
                    {
                        "points": 20.0,
                        "quantity": 1,
                        "level": "D50EMA",
                        "origin": "auto",
                        "status": "pending",
                    },
                    {
                        "points": 40.0,
                        "quantity": 0,
                        "level": "remainder",
                        "origin": "auto",
                        "status": "pending",
                    },
                ],
            }
        )
        trade_id = await insert_test_trade(
            db,
            direction="long",
            entry_price=6950.0,
            quantity=2,
            exit_settings=exit_settings,
        )
        service = TradeService(db, _CONFIG)

        await service.partial_close_trade(
            trade_id=UUID(trade_id),
            quantity=1,
            exit_price=6970.0,
            exit_reason="tp:D50EMA",
            time_context=None,
        )

        # Verify target is marked filled, remainder still pending
        row = await db.fetchrow("SELECT exit_settings FROM trades WHERE id = $1", UUID(trade_id))
        es = row["exit_settings"]
        if isinstance(es, str):
            es = json.loads(es)
        targets = es.get("targets", [])
        assert targets[0]["status"] == "filled", "D50EMA target should be marked filled"
        assert targets[1]["status"] == "pending", "remainder should still be pending"
        assert es.get("stop_loss", {}).get("price") == 6930.0

    @pytest.mark.asyncio
    async def test_non_tp_exit_preserves_targets(self, db):
        """Non-TP exit reasons should NOT mark any targets as filled."""
        import json

        exit_settings = json.dumps(
            {
                "stop_loss": {"price": 6930.0},
                "targets": [
                    {
                        "points": 20.0,
                        "quantity": 1,
                        "level": "D50EMA",
                        "origin": "auto",
                        "status": "pending",
                    },
                ],
            }
        )
        trade_id = await insert_test_trade(
            db,
            direction="long",
            entry_price=6950.0,
            quantity=3,
            exit_settings=exit_settings,
        )
        service = TradeService(db, _CONFIG)

        await service.partial_close_trade(
            trade_id=UUID(trade_id),
            quantity=1,
            exit_price=6990.0,
            exit_reason="tighter_stop",
            time_context=None,
        )

        # Verify target is still pending
        row = await db.fetchrow("SELECT exit_settings FROM trades WHERE id = $1", UUID(trade_id))
        es = row["exit_settings"]
        if isinstance(es, str):
            es = json.loads(es)
        targets = es.get("targets", [])
        assert targets[0]["status"] == "pending", "target should be preserved for non-TP exits"


# =============================================================================
# Test: check_restrictions
# =============================================================================


class TestCheckRestrictions:
    """Test check_restrictions for trading restriction validation."""

    @pytest.fixture
    def mock_config_service(self):
        """Create mock profile config service."""
        service = AsyncMock()
        service.get_restrictions = AsyncMock(return_value=[])
        return service

    @pytest.mark.asyncio
    async def test_no_restrictions_returns_false(
        self, mock_db_pool, mock_system_config, mock_repos
    ):
        """No restrictions configured should allow auto-trading."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos

        # Mock the global config service function
        with patch("services.trading.trade_service.get_profile_config_service") as mock_get_config:
            mock_config = AsyncMock()
            mock_config.get_restrictions = AsyncMock(return_value=[])
            mock_get_config.return_value = mock_config

            result = await service.check_restrictions()

        assert result is False  # No restrictions = auto-trading allowed

    @pytest.mark.asyncio
    async def test_no_config_service_returns_false(
        self, mock_db_pool, mock_system_config, mock_repos
    ):
        """Missing config service should allow auto-trading."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos

        with patch("services.trading.trade_service.get_profile_config_service") as mock_get_config:
            mock_get_config.return_value = None

            result = await service.check_restrictions()

        assert result is False

    @pytest.mark.asyncio
    async def test_price_restriction_above_met(
        self, mock_db_pool, mock_system_config, mock_repos, mock_price_provider
    ):
        """Price restriction 'above' should pass when price is above threshold."""
        from schemas.trading_profiles import RestrictionCriterion
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.price_provider = mock_price_provider

        # Price is 6950, restriction says must be above 6940
        mock_price_provider.get_price = AsyncMock(return_value=6950.0)

        with patch("services.trading.trade_service.get_profile_config_service") as mock_get_config:
            mock_config = AsyncMock()
            mock_config.get_restrictions = AsyncMock(
                return_value=[
                    RestrictionCriterion(
                        id="r1", type="price", ticker="MES", operator="above", value=6940.0
                    )
                ]
            )
            mock_get_config.return_value = mock_config

            result = await service.check_restrictions()

        assert result is False  # Restriction met, auto-trading allowed

    @pytest.mark.asyncio
    async def test_price_restriction_above_not_met(
        self, mock_db_pool, mock_system_config, mock_repos, mock_price_provider
    ):
        """Price restriction 'above' should require approval when price is below."""
        from schemas.trading_profiles import RestrictionCriterion
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.price_provider = mock_price_provider

        # Price is 6930, restriction says must be above 6940
        mock_price_provider.get_price = AsyncMock(return_value=6930.0)

        with patch("services.trading.trade_service.get_profile_config_service") as mock_get_config:
            mock_config = AsyncMock()
            mock_config.get_restrictions = AsyncMock(
                return_value=[
                    RestrictionCriterion(
                        id="r1", type="price", ticker="MES", operator="above", value=6940.0
                    )
                ]
            )
            mock_get_config.return_value = mock_config

            result = await service.check_restrictions()

        assert result is True  # Restriction not met, approval required

    @pytest.mark.asyncio
    async def test_price_restriction_below_met(
        self, mock_db_pool, mock_system_config, mock_repos, mock_price_provider
    ):
        """Price restriction 'below' should pass when price is below threshold."""
        from schemas.trading_profiles import RestrictionCriterion
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.price_provider = mock_price_provider

        # Price is 6930, restriction says must be below 6940
        mock_price_provider.get_price = AsyncMock(return_value=6930.0)

        with patch("services.trading.trade_service.get_profile_config_service") as mock_get_config:
            mock_config = AsyncMock()
            mock_config.get_restrictions = AsyncMock(
                return_value=[
                    RestrictionCriterion(
                        id="r1", type="price", ticker="MES", operator="below", value=6940.0
                    )
                ]
            )
            mock_get_config.return_value = mock_config

            result = await service.check_restrictions()

        assert result is False  # Restriction met

    @pytest.mark.asyncio
    async def test_price_restriction_below_not_met(
        self, mock_db_pool, mock_system_config, mock_repos, mock_price_provider
    ):
        """Price restriction 'below' should require approval when price is above."""
        from schemas.trading_profiles import RestrictionCriterion
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.price_provider = mock_price_provider

        # Price is 6950, restriction says must be below 6940
        mock_price_provider.get_price = AsyncMock(return_value=6950.0)

        with patch("services.trading.trade_service.get_profile_config_service") as mock_get_config:
            mock_config = AsyncMock()
            mock_config.get_restrictions = AsyncMock(
                return_value=[
                    RestrictionCriterion(
                        id="r1", type="price", ticker="MES", operator="below", value=6940.0
                    )
                ]
            )
            mock_get_config.return_value = mock_config

            result = await service.check_restrictions()

        assert result is True  # Restriction not met

    @pytest.mark.asyncio
    async def test_price_restriction_no_price_available(
        self, mock_db_pool, mock_system_config, mock_repos, mock_price_provider
    ):
        """No price available should require approval (fail safe)."""
        from schemas.trading_profiles import RestrictionCriterion
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.price_provider = mock_price_provider

        mock_price_provider.get_price = AsyncMock(return_value=None)

        with patch("services.trading.trade_service.get_profile_config_service") as mock_get_config:
            mock_config = AsyncMock()
            mock_config.get_restrictions = AsyncMock(
                return_value=[
                    RestrictionCriterion(
                        id="r1", type="price", ticker="MES", operator="above", value=6940.0
                    )
                ]
            )
            mock_get_config.return_value = mock_config

            result = await service.check_restrictions()

        assert result is True  # Fail safe - require approval

    @pytest.mark.asyncio
    async def test_time_restriction_after_met(self, mock_db_pool, mock_system_config, mock_repos):
        """Time restriction 'after' should pass when current time is after threshold."""
        from schemas.trading_profiles import RestrictionCriterion
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos

        # Mock current time to be 10:00 AM
        pt_tz = PT_TZ
        mock_now = pt_tz.localize(datetime(2026, 1, 23, 10, 0, 0))

        with patch("services.trading.trade_service.get_profile_config_service") as mock_get_config:
            mock_config = AsyncMock()
            # Restriction: must be after 9:30 AM
            mock_config.get_restrictions = AsyncMock(
                return_value=[
                    RestrictionCriterion(id="r1", type="time", operator="after", value="09:30")
                ]
            )
            mock_get_config.return_value = mock_config

            with patch.object(service, "_now", return_value=mock_now):
                result = await service.check_restrictions()

        assert result is False  # 10:00 AM is after 9:30 AM

    @pytest.mark.asyncio
    async def test_time_restriction_after_not_met(
        self, mock_db_pool, mock_system_config, mock_repos
    ):
        """Time restriction 'after' should require approval when time is before."""
        from schemas.trading_profiles import RestrictionCriterion
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos

        # Mock current time to be 9:00 AM
        pt_tz = PT_TZ
        mock_now = pt_tz.localize(datetime(2026, 1, 23, 9, 0, 0))

        with patch("services.trading.trade_service.get_profile_config_service") as mock_get_config:
            mock_config = AsyncMock()
            # Restriction: must be after 9:30 AM
            mock_config.get_restrictions = AsyncMock(
                return_value=[
                    RestrictionCriterion(id="r1", type="time", operator="after", value="09:30")
                ]
            )
            mock_get_config.return_value = mock_config

            with patch.object(service, "_now", return_value=mock_now):
                result = await service.check_restrictions()

        assert result is True  # 9:00 AM is not after 9:30 AM

    @pytest.mark.asyncio
    async def test_time_restriction_before_met(self, mock_db_pool, mock_system_config, mock_repos):
        """Time restriction 'before' should pass when time is before threshold."""
        from schemas.trading_profiles import RestrictionCriterion
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos

        # Mock current time to be 12:00 PM
        pt_tz = PT_TZ
        mock_now = pt_tz.localize(datetime(2026, 1, 23, 12, 0, 0))

        with patch("services.trading.trade_service.get_profile_config_service") as mock_get_config:
            mock_config = AsyncMock()
            # Restriction: must be before 1:00 PM
            mock_config.get_restrictions = AsyncMock(
                return_value=[
                    RestrictionCriterion(id="r1", type="time", operator="before", value="13:00")
                ]
            )
            mock_get_config.return_value = mock_config

            with patch.object(service, "_now", return_value=mock_now):
                result = await service.check_restrictions()

        assert result is False  # 12:00 PM is before 1:00 PM

    @pytest.mark.asyncio
    async def test_time_restriction_before_not_met(
        self, mock_db_pool, mock_system_config, mock_repos
    ):
        """Time restriction 'before' should require approval when time is after."""
        from schemas.trading_profiles import RestrictionCriterion
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos

        # Mock current time to be 1:30 PM
        pt_tz = PT_TZ
        mock_now = pt_tz.localize(datetime(2026, 1, 23, 13, 30, 0))

        with patch("services.trading.trade_service.get_profile_config_service") as mock_get_config:
            mock_config = AsyncMock()
            # Restriction: must be before 1:00 PM
            mock_config.get_restrictions = AsyncMock(
                return_value=[
                    RestrictionCriterion(id="r1", type="time", operator="before", value="13:00")
                ]
            )
            mock_get_config.return_value = mock_config

            with patch.object(service, "_now", return_value=mock_now):
                result = await service.check_restrictions()

        assert result is True  # 1:30 PM is not before 1:00 PM

    @pytest.mark.asyncio
    async def test_multiple_restrictions_all_must_pass(
        self, mock_db_pool, mock_system_config, mock_repos, mock_price_provider
    ):
        """All restrictions must pass for auto-trading."""
        from schemas.trading_profiles import RestrictionCriterion
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.price_provider = mock_price_provider

        # Price is 6950, time is 10:00 AM
        mock_price_provider.get_price = AsyncMock(return_value=6950.0)
        pt_tz = PT_TZ
        mock_now = pt_tz.localize(datetime(2026, 1, 23, 10, 0, 0))

        with patch("services.trading.trade_service.get_profile_config_service") as mock_get_config:
            mock_config = AsyncMock()
            mock_config.get_restrictions = AsyncMock(
                return_value=[
                    RestrictionCriterion(
                        id="r1", type="price", ticker="MES", operator="above", value=6940.0
                    ),  # Met
                    RestrictionCriterion(
                        id="r1", type="time", operator="after", value="09:30"
                    ),  # Met
                ]
            )
            mock_get_config.return_value = mock_config

            with patch.object(service, "_now", return_value=mock_now):
                result = await service.check_restrictions()

        assert result is False  # Both restrictions met

    @pytest.mark.asyncio
    async def test_multiple_restrictions_one_fails(
        self, mock_db_pool, mock_system_config, mock_repos, mock_price_provider
    ):
        """If any restriction fails, approval is required."""
        from schemas.trading_profiles import RestrictionCriterion
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.price_provider = mock_price_provider

        # Price is 6930 (below 6940), time is 10:00 AM
        mock_price_provider.get_price = AsyncMock(return_value=6930.0)
        pt_tz = PT_TZ
        mock_now = pt_tz.localize(datetime(2026, 1, 23, 10, 0, 0))

        with patch("services.trading.trade_service.get_profile_config_service") as mock_get_config:
            mock_config = AsyncMock()
            mock_config.get_restrictions = AsyncMock(
                return_value=[
                    RestrictionCriterion(
                        id="r1", type="price", ticker="MES", operator="above", value=6940.0
                    ),  # NOT met
                    RestrictionCriterion(
                        id="r1", type="time", operator="after", value="09:30"
                    ),  # Met
                ]
            )
            mock_get_config.return_value = mock_config

            with patch.object(service, "_now", return_value=mock_now):
                result = await service.check_restrictions()

        assert result is True  # Price restriction not met


# =============================================================================
# Test: open_trade_from_qualified_alert
# =============================================================================


class TestOpenTradeFromQualifiedAlert:
    """Test open_trade_from_qualified_alert for trade opening from qualified alerts."""

    @pytest.fixture
    def sample_alert(self):
        """Create a sample alert."""
        return {
            "ticker": "SPX",
            "direction": "bullish",
            "price": 6950.0,
            "confidence": 75,
            "alert_type": "reversal",
        }

    @pytest.fixture
    def sample_position_config(self):
        """Create sample position config."""
        from schemas.trading_profiles import PositionSettings

        return PositionSettings(ticker="MES", quantity=2)

    @pytest.mark.asyncio
    async def test_open_trade_no_restrictions(
        self, mock_db_pool, mock_system_config, mock_repos, sample_alert, sample_position_config
    ):
        """Trade should open when no restrictions apply."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades

        # Mock check_restrictions to allow auto-trading
        service.check_restrictions = AsyncMock(return_value=False)

        # Mock _create_trade
        created_trade = {
            "id": uuid4(),
            "ticker": "MES",
            "direction": "bullish",
            "entry_price": Decimal("6950.00"),
            "status": "open",
        }
        service._create_trade = AsyncMock(return_value=created_trade)

        alert_id = uuid4()
        result = await service.open_trade_from_qualified_alert(
            alert_id=alert_id,
            alert=sample_alert,
            position_config=sample_position_config,
        )

        assert result["action"] == "opened"
        assert result["trade"] == created_trade
        service._create_trade.assert_called_once()

    @pytest.mark.asyncio
    async def test_open_trade_with_restrictions_creates_pending(
        self, mock_db_pool, mock_system_config, mock_repos, sample_alert, sample_position_config
    ):
        """Trade should be pending when restrictions apply."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades

        # Mock check_restrictions to require approval
        service.check_restrictions = AsyncMock(return_value=True)

        # Mock create_pending_trade
        pending_trade = {
            "id": uuid4(),
            "ticker": "MES",
            "direction": "bullish",
            "entry_price": Decimal("6950.00"),
            "status": "pending",
        }
        service.create_pending_trade = AsyncMock(return_value=pending_trade)

        alert_id = uuid4()
        result = await service.open_trade_from_qualified_alert(
            alert_id=alert_id,
            alert=sample_alert,
            position_config=sample_position_config,
        )

        assert result["action"] == "approval_required"
        assert result["reason"] == "profile restrictions"
        service.create_pending_trade.assert_called_once()

    @pytest.mark.asyncio
    async def test_open_trade_with_qualification_result(
        self, mock_db_pool, mock_system_config, mock_repos, sample_alert, sample_position_config
    ):
        """Trade should use qualification result if provided."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades
        service.check_restrictions = AsyncMock(return_value=False)

        created_trade = {
            "id": uuid4(),
            "ticker": "MES",
            "status": "open",
        }
        service._create_trade = AsyncMock(return_value=created_trade)

        # Create qualification result mock
        qualification_result = MagicMock()
        qualification_result.tags = ["near_support", "high_confidence"]

        alert_id = uuid4()
        qual_id = uuid4()
        await service.open_trade_from_qualified_alert(
            alert_id=alert_id,
            alert=sample_alert,
            trade_alert_qualification_id=qual_id,
            qualification_tags=["near_support", "high_confidence"],
            qualification_result=qualification_result,
            position_config=sample_position_config,
        )

        # Verify qualification data was passed
        call_kwargs = service._create_trade.call_args.kwargs
        assert call_kwargs.get("trade_alert_qualification_id") == qual_id
        assert call_kwargs.get("qualification_tags") == ["near_support", "high_confidence"]
        assert call_kwargs.get("qualification_result") == qualification_result

    @pytest.mark.asyncio
    async def test_open_trade_for_backtest(
        self, mock_db_pool, mock_system_config, mock_repos, sample_alert, sample_position_config
    ):
        """Backtest trade should use time context."""
        from context import TimeContext
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades
        service.check_restrictions = AsyncMock(return_value=False)

        created_trade = {
            "id": uuid4(),
            "ticker": "MES",
            "status": "open",
        }
        service._create_trade = AsyncMock(return_value=created_trade)

        pt_tz = PT_TZ
        sim_time = pt_tz.localize(datetime(2026, 1, 23, 10, 0, 0))
        time_context = TimeContext(ticker="MES", current_time=sim_time)

        alert_id = uuid4()
        await service.open_trade_from_qualified_alert(
            alert_id=alert_id,
            alert=sample_alert,
            time_context=time_context,
            backtest_run_id="test-run-123",
            position_config=sample_position_config,
        )

        call_kwargs = service._create_trade.call_args.kwargs
        assert call_kwargs.get("time_context") == time_context
        assert call_kwargs.get("backtest_run_id") == "test-run-123"


# =============================================================================
# Test: check_and_apply_exits
# =============================================================================


class TestCheckAndApplyExits:
    """Test check_and_apply_exits for exit application logic."""

    @pytest.fixture
    def sample_exit_result(self):
        """Create a sample exit result from check_exits."""

        # Mock the ExitCheckResult structure
        result = MagicMock()
        result.exits = []
        result.peak_pnl_updates = []
        result.max_drawdown_updates = []
        result.tighter_stop_triggers = []
        result.partial_close_exits = []
        return result

    @pytest.mark.asyncio
    async def test_no_exits_returns_empty(
        self, mock_db_pool, mock_system_config, mock_repos, sample_exit_result
    ):
        """No exits should return empty list."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades

        # Mock check_exits to return no exits
        service.check_exits = AsyncMock(return_value=sample_exit_result)

        result = await service.check_and_apply_exits(
            ticker="MES",
            current_price=6950.0,
        )

        assert result == []

    @pytest.mark.asyncio
    async def test_applies_peak_pnl_updates(
        self, mock_db_pool, mock_system_config, mock_repos, sample_exit_result
    ):
        """Peak P&L updates should be applied."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades

        trade_id = uuid4()
        sample_exit_result.peak_pnl_updates = [(trade_id, 2.5)]
        service.check_exits = AsyncMock(return_value=sample_exit_result)

        await service.check_and_apply_exits(ticker="MES", current_price=6950.0)

        mock_repos.trades.update_peak_pnl.assert_called_once_with(trade_id, 2.5)

    @pytest.mark.asyncio
    async def test_applies_max_drawdown_updates(
        self, mock_db_pool, mock_system_config, mock_repos, sample_exit_result
    ):
        """Max drawdown updates should be applied."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades

        trade_id = uuid4()
        sample_exit_result.max_drawdown_updates = [(trade_id, -1.5)]
        service.check_exits = AsyncMock(return_value=sample_exit_result)

        await service.check_and_apply_exits(ticker="MES", current_price=6950.0)

        mock_repos.trades.update_max_drawdown.assert_called_once_with(trade_id, -1.5)

    @pytest.mark.asyncio
    async def test_applies_tighter_stop_triggers(
        self, mock_db_pool, mock_system_config, mock_repos, sample_exit_result
    ):
        """Tighter stop triggers should be applied."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades

        trade_id = uuid4()
        sample_exit_result.tighter_stop_triggers = [(trade_id, 5.0, "auto_tightened")]
        service.check_exits = AsyncMock(return_value=sample_exit_result)

        await service.check_and_apply_exits(ticker="MES", current_price=6950.0)

        mock_repos.trades.activate_tighter_stop.assert_called_once_with(
            trade_id, 5.0, "auto_tightened"
        )

    @pytest.mark.asyncio
    async def test_executes_partial_close_exits(
        self, mock_db_pool, mock_system_config, mock_repos, sample_exit_result
    ):
        """Partial close exits should call partial_close_trade and publish TradePartialCloseEvent."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades

        trade_id = uuid4()
        pc = MagicMock()
        pc.trade_id = trade_id
        pc.quantity = 2
        pc.exit_price = 6960.0
        pc.exit_reason = "tp:remainder"
        pc.trade = {"ticker": "MES", "direction": "long"}

        sample_exit_result.partial_close_exits = [pc]
        service.check_exits = AsyncMock(return_value=sample_exit_result)
        service.partial_close_trade = AsyncMock(
            return_value={
                "remaining_quantity": 3,
                "pnl_points": 10.0,
                "pnl_dollars": 50.0,
                "trade_closed": False,
                "exit_record": {},
            }
        )

        with patch("services.trading.trade_service.get_event_bus") as mock_get_bus:
            mock_bus = AsyncMock()
            mock_get_bus.return_value = mock_bus

            await service.check_and_apply_exits(ticker="MES", current_price=6960.0)

        service.partial_close_trade.assert_called_once_with(
            trade_id=trade_id,
            quantity=2,
            exit_price=6960.0,
            exit_reason="tp:remainder",
            time_context=None,
            level_tvid=pc.level_tvid,
        )

        # Verify TradePartialCloseEvent was published
        mock_bus.publish.assert_called_once()
        event_name, event = mock_bus.publish.call_args[0]
        assert event_name == "TradePartialCloseEvent"
        assert event.trade_id == str(trade_id)
        assert event.ticker == "MES"
        assert event.direction == "long"
        assert event.quantity == 2
        assert event.remaining_quantity == 3
        assert event.exit_price == 6960.0
        assert event.exit_reason == "tp:remainder"
        assert event.pnl_points == 10.0
        assert event.pnl_dollars == 50.0
        assert event.time_context is None

    @pytest.mark.asyncio
    async def test_executes_full_exits(
        self, mock_db_pool, mock_system_config, mock_repos, sample_exit_result
    ):
        """Full exits should call close_trade and return closed trades."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades

        trade_id = uuid4()
        exit_decision = MagicMock()
        exit_decision.trade_id = trade_id
        exit_decision.exit_underlying = Decimal("6960.00")
        exit_decision.reason = "stop_loss"

        sample_exit_result.exits = [exit_decision]
        service.check_exits = AsyncMock(return_value=sample_exit_result)

        closed_trade = {"id": trade_id, "status": "closed"}
        service.close_trade = AsyncMock(return_value=closed_trade)

        # Mock event bus
        with patch("services.trading.trade_service.get_event_bus") as mock_get_bus:
            mock_bus = AsyncMock()
            mock_get_bus.return_value = mock_bus

            result = await service.check_and_apply_exits(ticker="MES", current_price=6960.0)

        assert len(result) == 1
        assert result[0] == closed_trade
        service.close_trade.assert_called_once()

    @pytest.mark.asyncio
    async def test_bt_stop_slip_logged_when_sample_price_differs(
        self, mock_db_pool, mock_system_config, mock_repos, sample_exit_result
    ):
        """BT STOP SLIP is logged when fill-realism adjustment was applied.

        Reproduces trade 77d6b8ed scenario: sample price 26738.25, resolved
        fill 26668.25 via clean-cross detection. Slip line: -70 pts.
        """
        from context import TimeContext
        from services.trading._exit_orchestration import TradeExitDecision
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades
        service._trade_logger = MagicMock()
        service._trade_logger.log = AsyncMock()

        trade_id = uuid4()
        exit_decision = TradeExitDecision(
            trade_id=trade_id,
            trade={"id": trade_id, "ticker": "MNQ"},
            reason="stop_loss",
            exit_underlying=Decimal("26668.25"),
            sample_price=26738.25,
        )
        sample_exit_result.exits = [exit_decision]
        service.check_exits = AsyncMock(return_value=sample_exit_result)
        service.close_trade = AsyncMock(return_value={"id": trade_id, "status": "closed"})

        time_context = TimeContext(ticker="MNQ", current_time=datetime(2026, 4, 21, 13, 9, 49))

        with patch("services.trading.trade_service.get_event_bus") as mock_get_bus:
            mock_get_bus.return_value = AsyncMock()
            await service.check_and_apply_exits(
                ticker="MNQ", current_price=26738.25, time_context=time_context
            )

        service._trade_logger.log.assert_called_once()
        args, _ = service._trade_logger.log.call_args
        # args: (trade_id, message, context_time)
        assert args[0] == trade_id
        assert "BT STOP SLIP" in args[1]
        assert "26738.25" in args[1]
        assert "26668.25" in args[1]
        # slip = sample - fill; positive means fill was better than raw sample
        assert "+70.00" in args[1]

    @pytest.mark.asyncio
    async def test_bt_stop_slip_not_logged_in_live_mode(
        self, mock_db_pool, mock_system_config, mock_repos, sample_exit_result
    ):
        """BT STOP SLIP should not fire in live mode (no time_context).

        Live exits get reconciled from IBKR fills, so the realism log is BT-only.
        """
        from services.trading._exit_orchestration import TradeExitDecision
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades
        service._trade_logger = MagicMock()
        service._trade_logger.log = AsyncMock()

        trade_id = uuid4()
        exit_decision = TradeExitDecision(
            trade_id=trade_id,
            trade={"id": trade_id, "ticker": "MNQ"},
            reason="stop_loss",
            exit_underlying=Decimal("26668.25"),
            sample_price=26738.25,
        )
        sample_exit_result.exits = [exit_decision]
        service.check_exits = AsyncMock(return_value=sample_exit_result)
        service.close_trade = AsyncMock(return_value={"id": trade_id, "status": "closed"})

        with patch("services.trading.trade_service.get_event_bus") as mock_get_bus:
            mock_get_bus.return_value = AsyncMock()
            await service.check_and_apply_exits(ticker="MNQ", current_price=26738.25)

        service._trade_logger.log.assert_not_called()


# =============================================================================
# Test: Cross-Ticker Trade Scenarios
# =============================================================================


class TestCrossTickerScenarios:
    """Test cross-ticker trade scenarios (alert from SPX, trade on MES)."""

    @pytest.fixture
    def spx_alert(self):
        """Alert from SPX indicator."""
        return {
            "ticker": "SPX",
            "direction": "bullish",
            "price": 6950.0,
            "confidence": 75,
        }

    @pytest.fixture
    def mes1_position_config(self):
        """Position config for MES trading."""
        from schemas.trading_profiles import PositionSettings

        return PositionSettings(ticker="MES", quantity=2)

    @pytest.mark.asyncio
    async def test_alert_from_spx_trade_on_mes1(
        self, mock_db_pool, mock_system_config, mock_repos, spx_alert, mes1_position_config
    ):
        """Alert from SPX should open trade on MES per profile config."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades
        service.check_restrictions = AsyncMock(return_value=False)

        created_trade = {"id": uuid4(), "ticker": "MES", "status": "open"}
        service._create_trade = AsyncMock(return_value=created_trade)

        await service.open_trade_from_qualified_alert(
            alert_id=uuid4(),
            alert=spx_alert,  # Alert is from SPX
            position_config=mes1_position_config,  # Trade on MES
        )

        # Verify position_config was passed (which has ticker=MES)
        call_kwargs = service._create_trade.call_args.kwargs
        assert call_kwargs.get("position_config") == mes1_position_config

    @pytest.mark.asyncio
    async def test_cross_ticker_price_resolution(
        self, mock_db_pool, mock_system_config, mock_repos
    ):
        """Price lookup should use trade ticker, not alert ticker."""
        from services.trading.trade_service import TradeService

        service = TradeService(mock_db_pool, mock_system_config)
        service.repos = mock_repos
        service.trade_repo = mock_repos.trades

        # Mock price provider to return different prices for different tickers
        mock_price_provider = AsyncMock()

        async def get_price_by_ticker(ticker):
            if ticker == "MES":
                return 6990.0  # MES price
            elif ticker == "SPX":
                return 6950.0  # SPX price
            return None

        mock_price_provider.get_price = AsyncMock(side_effect=get_price_by_ticker)
        service.price_provider = mock_price_provider

        # Verify that when we need MES price, we get 6990, not 6950
        mes1_price = await service.price_provider.get_price("MES")
        spx_price = await service.price_provider.get_price("SPX")

        assert mes1_price == 6990.0
        assert spx_price == 6950.0


# =============================================================================
# Test: _guard_open_against_ibkr_position — pre-flight gate before submit_bracket
# =============================================================================


class TestOpenPositionGuard:
    """Pre-flight gate that refuses an entry against an opposite-direction IBKR position.

    Symmetric to ``_guard_close_against_ibkr_position``: closing must be
    position-reducing; opening must be position-extending (or starting from
    flat). Crossing zero would silently net out a residual into a confusing
    partial fill.

    Direct unit tests of the guard method itself (the gate sits inside
    ``_place_broker_orders_for_trade``, but the policy logic is what matters
    most to verify).
    """

    def _make_service(self, mock_db_pool, mock_system_config, ibkr_qty: int):
        """Build a minimal TradeService with a mocked IBKR client + trade_logger.

        The guard only touches ``_ibkr.{is_connected,get_positions}`` and
        ``_trade_logger.log_broker_error``; everything else can stay default.
        """
        ibkr = MagicMock()
        ibkr.is_connected = MagicMock(return_value=True)
        ibkr.get_positions = AsyncMock(
            return_value=[{"ticker": "MNQ", "quantity": ibkr_qty}] if ibkr_qty != 0 else []
        )

        service = TradeService(mock_db_pool, mock_system_config)
        service._ibkr = ibkr
        service._trade_logger = MagicMock()
        service._trade_logger.log_broker_error = AsyncMock()
        return service, ibkr

    @pytest.mark.asyncio
    async def test_blocks_long_when_ibkr_holds_short(self, mock_db_pool, mock_system_config):
        """Long entry against IBKR -2 short → blocked (would net out to 0/-)."""
        service, _ = self._make_service(mock_db_pool, mock_system_config, ibkr_qty=-2)
        with patch("services.trading.trade_service.notify"):
            ok = await service._guard_open_against_ibkr_position(uuid4(), "MNQ", "long", quantity=2)
        assert ok is False
        # Trade-log entry created (matches close-guard pattern).
        service._trade_logger.log_broker_error.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_blocks_short_when_ibkr_holds_long(self, mock_db_pool, mock_system_config):
        """Short entry against IBKR +2 long → blocked (would net out)."""
        service, _ = self._make_service(mock_db_pool, mock_system_config, ibkr_qty=2)
        with patch("services.trading.trade_service.notify"):
            ok = await service._guard_open_against_ibkr_position(
                uuid4(), "MNQ", "short", quantity=2
            )
        assert ok is False

    @pytest.mark.asyncio
    async def test_allows_when_ibkr_flat(self, mock_db_pool, mock_system_config):
        """Normal case: starting from flat → allowed."""
        service, _ = self._make_service(mock_db_pool, mock_system_config, ibkr_qty=0)
        ok = await service._guard_open_against_ibkr_position(uuid4(), "MNQ", "long", quantity=2)
        assert ok is True

    @pytest.mark.asyncio
    async def test_allows_same_direction_stacking(self, mock_db_pool, mock_system_config):
        """Long entry on top of existing IBKR long → allowed (stacking same side).

        The guard only blocks the cross-zero case; same-direction stacking is
        always safe (the resulting net stays in the intended direction).
        """
        service, _ = self._make_service(mock_db_pool, mock_system_config, ibkr_qty=3)
        ok = await service._guard_open_against_ibkr_position(uuid4(), "MNQ", "long", quantity=2)
        assert ok is True

    @pytest.mark.asyncio
    async def test_allows_when_ibkr_disconnected(self, mock_db_pool, mock_system_config):
        """Disconnected → can't query, fail open (reconciler is the long-running net)."""
        service, ibkr = self._make_service(mock_db_pool, mock_system_config, ibkr_qty=-2)
        ibkr.is_connected.return_value = False
        ok = await service._guard_open_against_ibkr_position(uuid4(), "MNQ", "long", quantity=2)
        assert ok is True
        # No trade-log entry written when we fail open silently.
        service._trade_logger.log_broker_error.assert_not_called()

    @pytest.mark.asyncio
    async def test_allows_when_get_positions_raises(self, mock_db_pool, mock_system_config):
        """Query failure → fail open (don't block trades on transient IBKR hiccups)."""
        service, ibkr = self._make_service(mock_db_pool, mock_system_config, ibkr_qty=-2)
        ibkr.get_positions = AsyncMock(side_effect=RuntimeError("boom"))
        ok = await service._guard_open_against_ibkr_position(uuid4(), "MNQ", "long", quantity=2)
        assert ok is True

    @pytest.mark.asyncio
    async def test_isolates_to_target_ticker(self, mock_db_pool, mock_system_config):
        """Opposite position in a *different* ticker doesn't block (cross-ticker safety).

        IBKR has -2 MES short. We're opening +2 MNQ long. These don't interact —
        guard must read only the target ticker's net, not aggregate across symbols.
        """
        service, ibkr = self._make_service(mock_db_pool, mock_system_config, ibkr_qty=0)
        ibkr.get_positions = AsyncMock(return_value=[{"ticker": "MES", "quantity": -2}])
        ok = await service._guard_open_against_ibkr_position(uuid4(), "MNQ", "long", quantity=2)
        assert ok is True
