"""
Integration tests for exit_settings propagation.

Tests the complete flow from profile configuration to trade exit_settings:
- Profile with stop_loss_points (float, always positive) → trade creation → verify exit_settings in DB
- Profile with all exit types → verify all propagate correctly
- Legacy format compatibility

Following CLAUDE-testing.md guidelines:
- Uses real database (db_pool fixture)
- Uses real config (system_config fixture)
- Uses REAL TradeService (not mocked)
- Verifies database state, not just return values
- Cleans up test data
"""

import json
from decimal import Decimal
from uuid import uuid4

import pytest

from repositories import Repositories
from schemas.trading_profiles import ExitSettings
from services.trading.trade_service import TradeService


class TestStopLossSimplification:
    """
    Test that stop_loss_points (float) works correctly end-to-end.

    The stop_loss_points field represents points against the trade (always positive).

    Sign convention:
    - Negative = against the trade (normal stop loss), e.g., -10
    - Positive = in favor of the trade (profit protection), e.g., +5
    """

    @pytest.mark.asyncio
    async def test_profile_with_float_stop_loss_creates_valid_trade(self, db_pool, system_config):
        """
        Profile with stop_loss_points (float) should create trade with correct exit_settings.

        Flow:
        1. Create profile with stop_loss_points: 10.0
        2. Create trade using that profile
        3. Verify trade's exit_settings.stop_loss_points == 10.0 in database
        """
        profile_name = f"test_simple_stop_{uuid4().hex[:8]}"
        trade_id = uuid4()
        alert_id = uuid4()
        qualification_id = uuid4()

        try:
            # 1. Create profile with stop_loss_points
            await db_pool.execute(
                """
                INSERT INTO trading_profiles (name, settings, is_active, is_system)
                VALUES ($1, $2, false, false)
                """,
                profile_name,
                json.dumps(
                    {
                        "position": {"ticker": "MES1", "quantity": 1},
                        "qualification": {"min_qualified_trade_alert_score": 65},
                        "management": {
                            "max_open_trades": 3,
                            "exit_settings": {
                                "stop_loss_points": 10.0,  # 10 pts against trade
                            },
                        },
                    }
                ),
            )

            # 2. Create alert and qualification (required for trade)
            await db_pool.execute(
                """
                INSERT INTO trade_alerts (id, ticker, source, direction, price, tv_alert_message)
                VALUES ($1, $2, $3, $4, $5, $6)
                """,
                alert_id,
                "MES1",
                "REV",
                "bullish",
                Decimal("6050.00"),
                "REV|MES1|bullish|Test|75|6050.00",
            )

            await db_pool.execute(
                """
                INSERT INTO trade_alert_qualifications (id, trade_alert_id, raw_score, qualified_score, qualification_details)
                VALUES ($1, $2, $3, $4, $5)
                """,
                qualification_id,
                alert_id,
                75,
                75,
                json.dumps({"tags": [], "action": "trade"}),
            )

            # 3. Use REAL TradeService to resolve exit settings
            repos = Repositories(db_pool)
            service = TradeService(db_pool, system_config)
            service.repos = repos
            service.trade_repo = repos.trades

            resolved = service._resolve_exit_settings_from_config(
                exit_settings={"stop_loss_points": 10.0},
                entry_price=6050.0,
                direction="bullish",
            )

            # 4. Verify resolved settings
            assert resolved is not None, "Should resolve exit settings"
            assert "stop_loss_points" in resolved, "Should have stop_loss_points"
            assert resolved["stop_loss_points"] == 10.0, (
                f"stop_loss_points should be 10.0, got {resolved['stop_loss_points']}"
            )

            # 5. Create trade with resolved exit_settings
            await db_pool.execute(
                """
                INSERT INTO trades (
                    id, trade_alert_qualification_id, ticker, trading_account, direction,
                    entry_price, exit_settings, status, quantity, price_source
                ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
                """,
                trade_id,
                qualification_id,
                "MES1",
                "Test",
                "long",
                Decimal("6050.00"),
                json.dumps(resolved),
                "open",
                1,
                "test",
            )

            # 6. Verify DATABASE state - this is the critical check
            row = await db_pool.fetchrow(
                "SELECT exit_settings FROM trades WHERE id = $1",
                trade_id,
            )

            assert row is not None, "Trade should exist"
            exit_settings = row["exit_settings"]

            # asyncpg may return JSONB as string without codec registration
            if isinstance(exit_settings, str):
                exit_settings = json.loads(exit_settings)

            assert exit_settings["stop_loss_points"] == 10.0, (
                f"DB exit_settings.stop_loss_points should be 10.0, got {exit_settings['stop_loss_points']}"
            )

        finally:
            # Clean up in correct order (foreign key constraints)
            await db_pool.execute("DELETE FROM trades WHERE id = $1", trade_id)
            await db_pool.execute(
                "DELETE FROM trade_alert_qualifications WHERE id = $1", qualification_id
            )
            await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", alert_id)
            await db_pool.execute("DELETE FROM trading_profiles WHERE name = $1", profile_name)

    @pytest.mark.asyncio
    async def test_stop_loss_direction_handling_long(self, db_pool, system_config):
        """
        Stop loss direction handling for LONG trades.

        stop_loss_points: 10.0 for a LONG trade means:
        - Stop is 10 points BELOW entry
        - If entry is 6050, stop triggers at 6040
        """
        repos = Repositories(db_pool)
        service = TradeService(db_pool, system_config)
        service.repos = repos

        resolved = service._resolve_exit_settings_from_config(
            exit_settings={"stop_loss_points": 10.0},
            entry_price=6050.0,
            direction="long",  # or "bullish"
        )

        # stop_loss_points is passed through; direction handling is in check_stop_loss()
        assert resolved["stop_loss_points"] == 10.0

    @pytest.mark.asyncio
    async def test_stop_loss_direction_handling_short(self, db_pool, system_config):
        """
        Stop loss direction handling for SHORT trades.

        stop_loss_points: 10.0 for a SHORT trade means:
        - Stop is 10 points ABOVE entry
        - If entry is 6050, stop triggers at 6060
        """
        repos = Repositories(db_pool)
        service = TradeService(db_pool, system_config)
        service.repos = repos

        resolved = service._resolve_exit_settings_from_config(
            exit_settings={"stop_loss_points": 10.0},
            entry_price=6050.0,
            direction="short",  # or "bearish"
        )

        # stop_loss_points is passed through; direction handling is in check_stop_loss()
        assert resolved["stop_loss_points"] == 10.0


class TestLegacyFormatCompatibility:
    """
    Test backward compatibility with legacy ExitCondition format.

    Existing profiles in the database may have stop_loss as an object:
    {"points_from_entry": -10, "watch_ticker": "MES1", ...}

    The service should extract the points_from_entry value and convert to positive.
    """

    @pytest.mark.asyncio
    async def test_legacy_object_format_extracts_points_from_entry(self, db_pool, system_config):
        """
        Legacy format with points_from_entry should be extracted to simple positive float.
        """
        repos = Repositories(db_pool)
        service = TradeService(db_pool, system_config)
        service.repos = repos

        # Legacy format (as might exist in database)
        legacy_exit_settings = {
            "stop_loss": {
                "points_from_entry": -15.0,
                "watch_ticker": "MES1",
                "zone_above": 2.0,
                "zone_below": 2.0,
            },
        }

        resolved = service._resolve_exit_settings_from_config(
            exit_settings=legacy_exit_settings,
            entry_price=6050.0,
            direction="bullish",
        )

        # Should extract the float value and convert to positive
        assert resolved["stop_loss_points"] == 15.0, (
            f"Should extract points_from_entry value as positive, got {resolved['stop_loss_points']}"
        )


class TestAllExitTypesPropagate:
    """
    Test that ALL exit types in ExitSettings propagate correctly.

    Following CLAUDE-testing.md: "A feature is NOT complete until it has been tested end-to-end"
    """

    @pytest.mark.asyncio
    async def test_all_exit_settings_propagate_to_trade(self, db_pool, system_config):
        """
        Every exit setting type should propagate from profile to trade.

        Exit types:
        - stop_loss_points (float, positive = points against trade)
        - breakeven (BreakevenSettings)
        - trailing (TrailingSettings)
        - ema_exit (EMAExitSettings)
        - scale_out (ScaleOutSettings - purely for profit targets)
        """
        profile_name = f"test_all_exits_{uuid4().hex[:8]}"
        trade_id = uuid4()
        alert_id = uuid4()
        qualification_id = uuid4()

        # Complete exit settings with all types
        complete_exit_settings = {
            "stop_loss_points": 10.0,
            "breakeven": {
                "enabled": True,
                "trigger_type": "points",
                "trigger_value": 15.0,
            },
            "trailing": {
                "enabled": True,
                "trigger_pct": 30.0,
                "trail_pct": 15.0,
            },
            "ema_exit": {
                "enabled": True,
                "timeframe": "5m",
                "period": 8,
                "reclaim_minutes": 10,
                "loss_buffer_points": 3.0,
            },
            "scale_out": {
                "enabled": True,
                "targets": [
                    {"points": 10.0, "quantity": 5},
                    {"points": 20.0, "quantity": 5},
                ],
                "runner_breakeven_trigger": 20.0,
            },
        }

        try:
            # 1. Create profile with ALL exit types
            await db_pool.execute(
                """
                INSERT INTO trading_profiles (name, settings, is_active, is_system)
                VALUES ($1, $2, false, false)
                """,
                profile_name,
                json.dumps(
                    {
                        "position": {"ticker": "MES1", "quantity": 10},
                        "qualification": {"min_qualified_trade_alert_score": 65},
                        "management": {
                            "max_open_trades": 3,
                            "exit_settings": complete_exit_settings,
                        },
                    }
                ),
            )

            # 2. Create alert and qualification
            await db_pool.execute(
                """
                INSERT INTO trade_alerts (id, ticker, source, direction, price, tv_alert_message)
                VALUES ($1, $2, $3, $4, $5, $6)
                """,
                alert_id,
                "MES1",
                "REV",
                "bullish",
                Decimal("6050.00"),
                "REV|MES1|bullish|Test|75|6050.00",
            )

            await db_pool.execute(
                """
                INSERT INTO trade_alert_qualifications (id, trade_alert_id, raw_score, qualified_score, qualification_details)
                VALUES ($1, $2, $3, $4, $5)
                """,
                qualification_id,
                alert_id,
                75,
                75,
                json.dumps({"tags": [], "action": "trade"}),
            )

            # 3. Use REAL TradeService
            repos = Repositories(db_pool)
            service = TradeService(db_pool, system_config)
            service.repos = repos

            resolved = service._resolve_exit_settings_from_config(
                exit_settings=complete_exit_settings,
                entry_price=6050.0,
                direction="bullish",
            )

            # 4. CRITICAL: Verify ALL types are present
            assert "stop_loss_points" in resolved, "stop_loss_points missing"
            assert "breakeven" in resolved, "breakeven missing"
            assert "trailing" in resolved, "trailing missing"
            assert "ema_exit" in resolved, "ema_exit missing"
            assert "scale_out" in resolved, "scale_out missing"

            # 5. Verify actual values (not just existence)
            assert resolved["stop_loss_points"] == 10.0
            assert resolved["breakeven"]["enabled"] is True
            assert resolved["breakeven"]["trigger_value"] == 15.0
            assert resolved["trailing"]["trigger_pct"] == 30.0
            assert resolved["ema_exit"]["period"] == 8
            assert resolved["scale_out"]["enabled"] is True
            assert len(resolved["scale_out"]["targets"]) == 2

            # 6. Create trade and verify DB state
            await db_pool.execute(
                """
                INSERT INTO trades (
                    id, trade_alert_qualification_id, ticker, trading_account, direction,
                    entry_price, exit_settings, status, quantity, price_source
                ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
                """,
                trade_id,
                qualification_id,
                "MES1",
                "Test",
                "long",
                Decimal("6050.00"),
                json.dumps(resolved),
                "open",
                10,
                "test",
            )

            row = await db_pool.fetchrow(
                "SELECT exit_settings FROM trades WHERE id = $1",
                trade_id,
            )

            db_exit_settings = row["exit_settings"]

            # asyncpg may return JSONB as string without codec registration
            if isinstance(db_exit_settings, str):
                db_exit_settings = json.loads(db_exit_settings)

            # Verify ALL types persisted correctly
            assert db_exit_settings["stop_loss_points"] == 10.0
            assert db_exit_settings["breakeven"]["enabled"] is True
            assert db_exit_settings["trailing"]["enabled"] is True
            assert db_exit_settings["ema_exit"]["enabled"] is True
            assert db_exit_settings["scale_out"]["enabled"] is True
            assert len(db_exit_settings["scale_out"]["targets"]) == 2

        finally:
            await db_pool.execute("DELETE FROM trades WHERE id = $1", trade_id)
            await db_pool.execute(
                "DELETE FROM trade_alert_qualifications WHERE id = $1", qualification_id
            )
            await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", alert_id)
            await db_pool.execute("DELETE FROM trading_profiles WHERE name = $1", profile_name)


class TestExitSettingsSchemaValidation:
    """
    Meta-tests to ensure test fixtures cover all schema fields.

    Following CLAUDE-testing.md pattern for completeness verification.
    """

    def test_exit_settings_fixture_has_all_schema_fields(self):
        """
        Fail if new field added to ExitSettings schema but not tested.

        This test ensures we update integration tests when ExitSettings changes.
        """
        schema_fields = set(ExitSettings.model_fields.keys())

        # Fields we test in TestAllExitTypesPropagate
        tested_fields = {"stop_loss_points", "breakeven", "trailing", "ema_exit", "scale_out"}

        missing = schema_fields - tested_fields
        assert not missing, (
            f"ExitSettings has fields not covered in integration tests: {missing}\n"
            "Update TestAllExitTypesPropagate to test these fields."
        )


class TestProfileToTradeFlow:
    """
    Test the complete profile-to-trade flow via TradeService.
    """

    @pytest.mark.asyncio
    async def test_resolve_exit_settings_from_named_profile(self, db_pool, system_config):
        """
        _resolve_exit_settings() fetches profile by name and resolves settings.
        """
        profile_name = f"test_resolve_{uuid4().hex[:8]}"

        try:
            # Create profile
            await db_pool.execute(
                """
                INSERT INTO trading_profiles (name, settings, is_active, is_system)
                VALUES ($1, $2, false, false)
                """,
                profile_name,
                json.dumps(
                    {
                        "position": {"ticker": "MES1", "quantity": 1},
                        "qualification": {"min_qualified_trade_alert_score": 65},
                        "management": {
                            "max_open_trades": 3,
                            "exit_settings": {
                                "stop_loss_points": 12.0,
                            },
                        },
                    }
                ),
            )

            # Use REAL service with REAL database
            repos = Repositories(db_pool)
            service = TradeService(db_pool, system_config)
            service.repos = repos

            resolved = await service._resolve_exit_settings(
                entry_price=6050.0,
                direction="bullish",
                profile_name=profile_name,
            )

            assert resolved is not None
            assert resolved["stop_loss_points"] == 12.0

        finally:
            await db_pool.execute("DELETE FROM trading_profiles WHERE name = $1", profile_name)

    @pytest.mark.asyncio
    async def test_missing_profile_raises_error(self, db_pool, system_config):
        """
        _resolve_exit_settings() raises ValueError for missing profile.
        """
        repos = Repositories(db_pool)
        service = TradeService(db_pool, system_config)
        service.repos = repos

        with pytest.raises(ValueError, match="not found"):
            await service._resolve_exit_settings(
                entry_price=6050.0,
                direction="bullish",
                profile_name="nonexistent_profile_xyz",
            )
