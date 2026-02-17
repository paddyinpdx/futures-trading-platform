"""
Integration tests for FVGREV and REV stop loss derivation.

Verifies that:
- FVGREV trades derive their stop loss from the alert's extreme
  (cancel_pending_price), and that profile stop_loss_points can only tighten it.
- REV trades with use_alert_stop: true tighten stop to min(profile, alert extreme).
- REV trades without use_alert_stop use profile stop as-is.

Uses real database (db_pool fixture), real TradeService, real Repositories.
Only mock: price_provider (no live feed in tests).

Following CLAUDE-testing.md guidelines:
- Uses real database, not mocks
- Verifies database state (exit_settings in trades table)
- Cleans up test data
"""

import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from repositories import Repositories
from schemas.trading_profiles import PositionSettings
from services.trading.trade_service import TradeService

# Minimal profile settings for tests (no stop_loss_points)
PROFILE_SETTINGS_NO_STOP = {
    "position": {"ticker": "MES1", "quantity": 1},
    "qualification": {
        "gates": {},
        "alert_types": {"rev": {"enabled": True}},
    },
    "management": {
        "exit_settings": {},
        "max_open_trades": 1,
        "last_entry_time_during_rth": "12:30",
    },
}

# Profile with stop_loss_points = 5
PROFILE_SETTINGS_STOP_5 = {
    "position": {"ticker": "MES1", "quantity": 1},
    "qualification": {
        "gates": {},
        "alert_types": {"rev": {"enabled": True}},
    },
    "management": {
        "exit_settings": {"stop_loss_points": 5.0},
        "max_open_trades": 1,
        "last_entry_time_during_rth": "12:30",
    },
}

# Profile with stop_loss_points = 15 (wider than typical extreme)
PROFILE_SETTINGS_STOP_15 = {
    "position": {"ticker": "MES1", "quantity": 1},
    "qualification": {
        "gates": {},
        "alert_types": {"rev": {"enabled": True}},
    },
    "management": {
        "exit_settings": {"stop_loss_points": 15.0},
        "max_open_trades": 1,
        "last_entry_time_during_rth": "12:30",
    },
}


# Profile with stop_loss_points = 10 and use_alert_stop: true (for REV tests)
PROFILE_SETTINGS_ALERT_STOP_10 = {
    "position": {"ticker": "MES1", "quantity": 1},
    "qualification": {
        "gates": {},
        "alert_types": {"rev": {"enabled": True}},
    },
    "management": {
        "exit_settings": {"stop_loss_points": 10.0, "use_alert_stop": True},
        "max_open_trades": 1,
        "last_entry_time_during_rth": "12:30",
    },
}

# Profile with stop_loss_points = 10 but use_alert_stop: false (default)
PROFILE_SETTINGS_NO_ALERT_STOP_10 = {
    "position": {"ticker": "MES1", "quantity": 1},
    "qualification": {
        "gates": {},
        "alert_types": {"rev": {"enabled": True}},
    },
    "management": {
        "exit_settings": {"stop_loss_points": 10.0},
        "max_open_trades": 1,
        "last_entry_time_during_rth": "12:30",
    },
}

# Profile with use_alert_stop but no profile stop_loss_points
PROFILE_SETTINGS_ALERT_STOP_NO_PROFILE = {
    "position": {"ticker": "MES1", "quantity": 1},
    "qualification": {
        "gates": {},
        "alert_types": {"rev": {"enabled": True}},
    },
    "management": {
        "exit_settings": {"use_alert_stop": True},
        "max_open_trades": 1,
        "last_entry_time_during_rth": "12:30",
    },
}


def _make_fvgrev_alert(
    direction: str = "bullish",
    price: float = 6912.0,
    cancel_pending_price: float = 6905.0,
) -> dict:
    """Create a FVGREV alert dict."""
    return {
        "type": "trade_alert",
        "message": f"FVGREV|MES1|{direction}|{price}|Zone reversal|{cancel_pending_price}|6875|6900|2026-02-07T08:24:00",
        "ticker": "MES1",
        "direction": direction,
        "pattern_type": "Zone reversal",
        "price": price,
        "source": "FVGREV",
        "metadata": {
            "cancel_pending_price": cancel_pending_price,
            "zone_low": 6875.0,
            "zone_high": 6900.0,
            "confirm_time": "08:24",
        },
    }


def _make_rev_alert(direction: str = "bullish", price: float = 6912.0) -> dict:
    """Create a non-FVGREV alert (REV) without metadata for comparison."""
    return {
        "type": "trade_alert",
        "message": f"REV|MES1|{direction}|Reversal|{price}",
        "ticker": "MES1",
        "direction": direction,
        "pattern_type": "Reversal",
        "price": price,
        "source": "REV",
    }


def _make_rev_alert_with_stop(
    direction: str = "bullish",
    price: float = 6050.0,
    cancel_pending_price: float = 6045.0,
) -> dict:
    """Create a REV alert with intra-bar metadata (cancel_pending_price)."""
    return {
        "type": "trade_alert",
        "message": f"REV|MES1|{direction}|Pinbar|{price}|{cancel_pending_price}|2026-02-10T09:15:00",
        "ticker": "MES1",
        "direction": direction,
        "pattern_type": "Pinbar",
        "price": price,
        "source": "REV",
        "metadata": {
            "cancel_pending_price": cancel_pending_price,
            "confirm_time": "2026-02-10T09:15:00",
        },
    }


async def _seed_profile(db_pool, name: str, settings: dict) -> None:
    """Insert a trading profile into the database (inactive to avoid unique constraint)."""
    await db_pool.execute(
        """
        INSERT INTO trading_profiles (name, settings, is_active, is_system)
        VALUES ($1, $2::jsonb, false, false)
        ON CONFLICT (name) DO UPDATE SET settings = $2::jsonb
        """,
        name,
        json.dumps(settings),
    )


def _parse_jsonb(value):
    """Parse JSONB value that may come back as string from test DB pool."""
    if isinstance(value, str):
        return json.loads(value)
    return value


async def _cleanup(db_pool, trade_ids: list, profile_name: str) -> None:
    """Remove test data."""
    for tid in trade_ids:
        await db_pool.execute("DELETE FROM trades WHERE id = $1", tid)
    await db_pool.execute("DELETE FROM trading_profiles WHERE name = $1", profile_name)


POSITION_CONFIG = PositionSettings(ticker="MES1", quantity=1)


def _make_service(db_pool, system_config, entry_price: float = 6912.0):
    """Create TradeService with mocked price provider."""
    mock_price = AsyncMock()
    mock_price.get_price = AsyncMock(return_value=entry_price)

    repos = Repositories(db_pool)
    service = TradeService(db_pool, system_config, price_provider=mock_price)
    service.repos = repos
    service.trade_repo = repos.trades
    return service


class TestFVGREVStopLossDerivation:
    """
    Test that FVGREV trades derive stop loss from the alert's extreme.

    The alert's cancel_pending_price (extreme) is the natural stop level.
    Profile stop can only tighten it, never widen.
    """

    PROFILE = "test_fvgrev_stop"

    @pytest.mark.asyncio
    async def test_fvgrev_no_profile_stop_uses_extreme(self, db_pool, system_config):
        """No profile stop_loss_points -> use extreme delta as stop."""
        trade_ids = []
        try:
            await _seed_profile(db_pool, self.PROFILE, PROFILE_SETTINGS_NO_STOP)
            service = _make_service(db_pool, system_config, entry_price=6912.0)

            alert = _make_fvgrev_alert(
                direction="bullish", price=6912.0, cancel_pending_price=6905.0
            )

            trade = await service._create_trade(
                alert_id=uuid4(),
                alert=alert,
                account_name="Backtest",
                ticker="MES1",
                profile_name=self.PROFILE,
                position_config=POSITION_CONFIG,
            )
            trade_ids.append(trade["id"])

            # Verify in database
            row = await db_pool.fetchrow(
                "SELECT exit_settings FROM trades WHERE id = $1", trade["id"]
            )
            exit_settings = _parse_jsonb(row["exit_settings"])
            assert exit_settings is not None, "FVGREV trade must have exit_settings"
            assert exit_settings["stop_loss_points"] == pytest.approx(7.0), (
                f"Expected 7.0 (|6912-6905|), got {exit_settings['stop_loss_points']}"
            )

        finally:
            await _cleanup(db_pool, trade_ids, self.PROFILE)

    @pytest.mark.asyncio
    async def test_fvgrev_profile_stop_tighter_than_extreme(self, db_pool, system_config):
        """Profile stop (5pts) is tighter than extreme (7pts) -> use profile."""
        trade_ids = []
        try:
            await _seed_profile(db_pool, self.PROFILE, PROFILE_SETTINGS_STOP_5)
            service = _make_service(db_pool, system_config, entry_price=6912.0)

            alert = _make_fvgrev_alert(
                direction="bullish", price=6912.0, cancel_pending_price=6905.0
            )

            trade = await service._create_trade(
                alert_id=uuid4(),
                alert=alert,
                account_name="Backtest",
                ticker="MES1",
                profile_name=self.PROFILE,
                position_config=POSITION_CONFIG,
            )
            trade_ids.append(trade["id"])

            row = await db_pool.fetchrow(
                "SELECT exit_settings FROM trades WHERE id = $1", trade["id"]
            )
            exit_settings = _parse_jsonb(row["exit_settings"])
            assert exit_settings["stop_loss_points"] == pytest.approx(5.0), (
                f"Profile (5) tighter than extreme (7), expected 5.0, got {exit_settings['stop_loss_points']}"
            )

        finally:
            await _cleanup(db_pool, trade_ids, self.PROFILE)

    @pytest.mark.asyncio
    async def test_fvgrev_profile_stop_wider_than_extreme(self, db_pool, system_config):
        """Profile stop (15pts) is wider than extreme (7pts) -> use extreme."""
        trade_ids = []
        try:
            await _seed_profile(db_pool, self.PROFILE, PROFILE_SETTINGS_STOP_15)
            service = _make_service(db_pool, system_config, entry_price=6912.0)

            alert = _make_fvgrev_alert(
                direction="bullish", price=6912.0, cancel_pending_price=6905.0
            )

            trade = await service._create_trade(
                alert_id=uuid4(),
                alert=alert,
                account_name="Backtest",
                ticker="MES1",
                profile_name=self.PROFILE,
                position_config=POSITION_CONFIG,
            )
            trade_ids.append(trade["id"])

            row = await db_pool.fetchrow(
                "SELECT exit_settings FROM trades WHERE id = $1", trade["id"]
            )
            exit_settings = _parse_jsonb(row["exit_settings"])
            assert exit_settings["stop_loss_points"] == pytest.approx(7.0), (
                f"Extreme (7) tighter than profile (15), expected 7.0, got {exit_settings['stop_loss_points']}"
            )

        finally:
            await _cleanup(db_pool, trade_ids, self.PROFILE)

    @pytest.mark.asyncio
    async def test_fvgrev_bearish_uses_extreme(self, db_pool, system_config):
        """Bearish FVGREV: extreme above entry, stop derived correctly."""
        trade_ids = []
        try:
            await _seed_profile(db_pool, self.PROFILE, PROFILE_SETTINGS_NO_STOP)
            service = _make_service(db_pool, system_config, entry_price=6088.0)

            alert = _make_fvgrev_alert(
                direction="bearish", price=6088.0, cancel_pending_price=6095.0
            )

            trade = await service._create_trade(
                alert_id=uuid4(),
                alert=alert,
                account_name="Backtest",
                ticker="MES1",
                profile_name=self.PROFILE,
                position_config=POSITION_CONFIG,
            )
            trade_ids.append(trade["id"])

            row = await db_pool.fetchrow(
                "SELECT exit_settings FROM trades WHERE id = $1", trade["id"]
            )
            exit_settings = _parse_jsonb(row["exit_settings"])
            assert exit_settings["stop_loss_points"] == pytest.approx(7.0), (
                f"Expected 7.0 (|6088-6095|), got {exit_settings['stop_loss_points']}"
            )

        finally:
            await _cleanup(db_pool, trade_ids, self.PROFILE)

    @pytest.mark.asyncio
    async def test_non_fvgrev_alert_no_extreme_stop(self, db_pool, system_config):
        """REV alerts should not get extreme-based stop logic."""
        trade_ids = []
        try:
            await _seed_profile(db_pool, self.PROFILE, PROFILE_SETTINGS_NO_STOP)
            service = _make_service(db_pool, system_config, entry_price=6912.0)

            alert = _make_rev_alert(direction="bullish", price=6912.0)

            trade = await service._create_trade(
                alert_id=uuid4(),
                alert=alert,
                account_name="Backtest",
                ticker="MES1",
                profile_name=self.PROFILE,
                position_config=POSITION_CONFIG,
            )
            trade_ids.append(trade["id"])

            row = await db_pool.fetchrow(
                "SELECT exit_settings FROM trades WHERE id = $1", trade["id"]
            )
            # No stop configured in profile, no FVGREV override -> no exit_settings
            assert row["exit_settings"] is None, (
                f"REV alert should not get FVGREV stop, got {row['exit_settings']}"
            )

        finally:
            await _cleanup(db_pool, trade_ids, self.PROFILE)

    @pytest.mark.asyncio
    async def test_fvgrev_missing_metadata_no_crash(self, db_pool, system_config):
        """FVGREV alert with missing metadata should not crash, no stop injected."""
        trade_ids = []
        try:
            await _seed_profile(db_pool, self.PROFILE, PROFILE_SETTINGS_NO_STOP)
            service = _make_service(db_pool, system_config, entry_price=6912.0)

            alert = _make_fvgrev_alert()
            alert["metadata"] = None

            trade = await service._create_trade(
                alert_id=uuid4(),
                alert=alert,
                account_name="Backtest",
                ticker="MES1",
                profile_name=self.PROFILE,
                position_config=POSITION_CONFIG,
            )
            trade_ids.append(trade["id"])

            row = await db_pool.fetchrow(
                "SELECT exit_settings FROM trades WHERE id = $1", trade["id"]
            )
            # No metadata -> no extreme -> no stop
            assert row["exit_settings"] is None

        finally:
            await _cleanup(db_pool, trade_ids, self.PROFILE)


class TestRevAlertStop:
    """
    Test REV alert stop tightening via use_alert_stop profile setting.

    When use_alert_stop is true:
    - Stop is tightened to min(profile_stop, |entry - cancel_pending_price|)

    When use_alert_stop is false/unset:
    - Profile stop is used as-is, alert metadata ignored for stop calculation
    """

    PROFILE = "test_rev_alert_stop"

    @pytest.mark.asyncio
    async def test_rev_use_alert_stop_tightens_stop(self, db_pool, system_config):
        """REV with use_alert_stop=true: alert extreme (5pts) < profile (10pts) -> use 5."""
        trade_ids = []
        try:
            await _seed_profile(db_pool, self.PROFILE, PROFILE_SETTINGS_ALERT_STOP_10)
            service = _make_service(db_pool, system_config, entry_price=6050.0)

            alert = _make_rev_alert_with_stop(
                direction="bullish", price=6050.0, cancel_pending_price=6045.0
            )

            trade = await service._create_trade(
                alert_id=uuid4(),
                alert=alert,
                account_name="Backtest",
                ticker="MES1",
                profile_name=self.PROFILE,
                position_config=POSITION_CONFIG,
            )
            trade_ids.append(trade["id"])

            row = await db_pool.fetchrow(
                "SELECT exit_settings FROM trades WHERE id = $1", trade["id"]
            )
            exit_settings = _parse_jsonb(row["exit_settings"])
            assert exit_settings is not None
            assert exit_settings["stop_loss_points"] == pytest.approx(5.0), (
                f"Alert extreme (5) tighter than profile (10), expected 5.0, got {exit_settings['stop_loss_points']}"
            )

        finally:
            await _cleanup(db_pool, trade_ids, self.PROFILE)

    @pytest.mark.asyncio
    async def test_rev_use_alert_stop_profile_tighter(self, db_pool, system_config):
        """REV with use_alert_stop=true: profile (10pts) < alert extreme (12pts) -> use 10."""
        trade_ids = []
        try:
            await _seed_profile(db_pool, self.PROFILE, PROFILE_SETTINGS_ALERT_STOP_10)
            service = _make_service(db_pool, system_config, entry_price=6050.0)

            alert = _make_rev_alert_with_stop(
                direction="bullish",
                price=6050.0,
                cancel_pending_price=6038.0,  # 12 pts
            )

            trade = await service._create_trade(
                alert_id=uuid4(),
                alert=alert,
                account_name="Backtest",
                ticker="MES1",
                profile_name=self.PROFILE,
                position_config=POSITION_CONFIG,
            )
            trade_ids.append(trade["id"])

            row = await db_pool.fetchrow(
                "SELECT exit_settings FROM trades WHERE id = $1", trade["id"]
            )
            exit_settings = _parse_jsonb(row["exit_settings"])
            assert exit_settings is not None
            assert exit_settings["stop_loss_points"] == pytest.approx(10.0), (
                f"Profile (10) tighter than extreme (12), expected 10.0, got {exit_settings['stop_loss_points']}"
            )

        finally:
            await _cleanup(db_pool, trade_ids, self.PROFILE)

    @pytest.mark.asyncio
    async def test_rev_no_use_alert_stop_uses_profile(self, db_pool, system_config):
        """REV without use_alert_stop: profile stop used as-is, metadata ignored."""
        trade_ids = []
        try:
            await _seed_profile(db_pool, self.PROFILE, PROFILE_SETTINGS_NO_ALERT_STOP_10)
            service = _make_service(db_pool, system_config, entry_price=6050.0)

            # Alert has a 5pt extreme, but use_alert_stop is not set
            alert = _make_rev_alert_with_stop(
                direction="bullish",
                price=6050.0,
                cancel_pending_price=6045.0,  # 5 pts
            )

            trade = await service._create_trade(
                alert_id=uuid4(),
                alert=alert,
                account_name="Backtest",
                ticker="MES1",
                profile_name=self.PROFILE,
                position_config=POSITION_CONFIG,
            )
            trade_ids.append(trade["id"])

            row = await db_pool.fetchrow(
                "SELECT exit_settings FROM trades WHERE id = $1", trade["id"]
            )
            exit_settings = _parse_jsonb(row["exit_settings"])
            assert exit_settings is not None
            # Profile stop (10) should NOT be tightened because use_alert_stop is not set
            assert exit_settings["stop_loss_points"] == pytest.approx(10.0), (
                f"Expected profile stop 10.0 (use_alert_stop not set), got {exit_settings['stop_loss_points']}"
            )

        finally:
            await _cleanup(db_pool, trade_ids, self.PROFILE)

    @pytest.mark.asyncio
    async def test_rev_use_alert_stop_no_profile_stop(self, db_pool, system_config):
        """REV with use_alert_stop=true but no profile stop_loss_points -> use extreme."""
        trade_ids = []
        try:
            await _seed_profile(db_pool, self.PROFILE, PROFILE_SETTINGS_ALERT_STOP_NO_PROFILE)
            service = _make_service(db_pool, system_config, entry_price=6050.0)

            alert = _make_rev_alert_with_stop(
                direction="bullish",
                price=6050.0,
                cancel_pending_price=6043.0,  # 7 pts
            )

            trade = await service._create_trade(
                alert_id=uuid4(),
                alert=alert,
                account_name="Backtest",
                ticker="MES1",
                profile_name=self.PROFILE,
                position_config=POSITION_CONFIG,
            )
            trade_ids.append(trade["id"])

            row = await db_pool.fetchrow(
                "SELECT exit_settings FROM trades WHERE id = $1", trade["id"]
            )
            exit_settings = _parse_jsonb(row["exit_settings"])
            assert exit_settings is not None
            assert exit_settings["stop_loss_points"] == pytest.approx(7.0), (
                f"No profile stop, expected extreme (7.0), got {exit_settings['stop_loss_points']}"
            )

        finally:
            await _cleanup(db_pool, trade_ids, self.PROFILE)

    @pytest.mark.asyncio
    async def test_rev_use_alert_stop_bearish(self, db_pool, system_config):
        """Bearish REV with use_alert_stop: extreme above entry, tightened correctly."""
        trade_ids = []
        try:
            await _seed_profile(db_pool, self.PROFILE, PROFILE_SETTINGS_ALERT_STOP_10)
            service = _make_service(db_pool, system_config, entry_price=6080.0)

            alert = _make_rev_alert_with_stop(
                direction="bearish",
                price=6080.0,
                cancel_pending_price=6086.0,  # 6 pts
            )

            trade = await service._create_trade(
                alert_id=uuid4(),
                alert=alert,
                account_name="Backtest",
                ticker="MES1",
                profile_name=self.PROFILE,
                position_config=POSITION_CONFIG,
            )
            trade_ids.append(trade["id"])

            row = await db_pool.fetchrow(
                "SELECT exit_settings FROM trades WHERE id = $1", trade["id"]
            )
            exit_settings = _parse_jsonb(row["exit_settings"])
            assert exit_settings is not None
            assert exit_settings["stop_loss_points"] == pytest.approx(6.0), (
                f"Bearish extreme (6) < profile (10), expected 6.0, got {exit_settings['stop_loss_points']}"
            )

        finally:
            await _cleanup(db_pool, trade_ids, self.PROFILE)
