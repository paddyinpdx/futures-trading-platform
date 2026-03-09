"""
Integration tests for FVGREV and REV stop loss derivation.

Verifies that:
- FVGREV trades validate extreme distance against profile stop:
  - If extreme_delta > profile_stop → trade is skipped (AlertStopExceedsProfileError)
  - If extreme_delta <= profile_stop → trade opens with profile stop (never tightened)
  - If no profile stop → extreme is used as fallback
- REV trades with use_alert_stop: true follow the same logic.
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
from utils.exceptions import AlertStopExceedsProfileError

# Minimal profile settings for tests (no stop_loss)
PROFILE_SETTINGS_NO_STOP = {
    "position": {"ticker": "MES", "quantity": 1},
    "qualification": {
        "gates": {},
        "alert_types": {"rev": {"enabled": True}},
    },
    "management": {
        "exit_settings": {},
        "max_open_contracts_rth": 1,
        "last_entry_time_during_rth": "12:30",
    },
}

# Profile with stop_loss.initial = 5
PROFILE_SETTINGS_STOP_5 = {
    "position": {"ticker": "MES", "quantity": 1},
    "qualification": {
        "gates": {},
        "alert_types": {"rev": {"enabled": True}},
    },
    "management": {
        "exit_settings": {"stop_loss": {"initial": 5.0}},
        "max_open_contracts_rth": 1,
        "last_entry_time_during_rth": "12:30",
    },
}

# Profile with stop_loss.initial = 15 (wider than typical extreme)
PROFILE_SETTINGS_STOP_15 = {
    "position": {"ticker": "MES", "quantity": 1},
    "qualification": {
        "gates": {},
        "alert_types": {"rev": {"enabled": True}},
    },
    "management": {
        "exit_settings": {"stop_loss": {"initial": 15.0}},
        "max_open_contracts_rth": 1,
        "last_entry_time_during_rth": "12:30",
    },
}

# Profile with stop_loss.initial = 20 (wider than typical extreme, for skip test)
PROFILE_SETTINGS_STOP_20 = {
    "position": {"ticker": "MES", "quantity": 1},
    "qualification": {
        "gates": {},
        "alert_types": {"rev": {"enabled": True}},
    },
    "management": {
        "exit_settings": {"stop_loss": {"initial": 20.0}},
        "max_open_contracts_rth": 1,
        "last_entry_time_during_rth": "12:30",
    },
}


# Profile with stop_loss.initial = 10 and use_alert_stop: true (for REV tests)
PROFILE_SETTINGS_ALERT_STOP_10 = {
    "position": {"ticker": "MES", "quantity": 1},
    "qualification": {
        "gates": {},
        "alert_types": {"rev": {"enabled": True}},
    },
    "management": {
        "exit_settings": {"stop_loss": {"initial": 10.0}, "use_alert_stop": True},
        "max_open_contracts_rth": 1,
        "last_entry_time_during_rth": "12:30",
    },
}

# Profile with stop_loss.initial = 10 but use_alert_stop: false (default)
PROFILE_SETTINGS_NO_ALERT_STOP_10 = {
    "position": {"ticker": "MES", "quantity": 1},
    "qualification": {
        "gates": {},
        "alert_types": {"rev": {"enabled": True}},
    },
    "management": {
        "exit_settings": {"stop_loss": {"initial": 10.0}},
        "max_open_contracts_rth": 1,
        "last_entry_time_during_rth": "12:30",
    },
}

# Profile with use_alert_stop but no profile stop_loss
PROFILE_SETTINGS_ALERT_STOP_NO_PROFILE = {
    "position": {"ticker": "MES", "quantity": 1},
    "qualification": {
        "gates": {},
        "alert_types": {"rev": {"enabled": True}},
    },
    "management": {
        "exit_settings": {"use_alert_stop": True},
        "max_open_contracts_rth": 1,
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
        "message": f"FVGREV|MES|{direction}|{price}|Zone reversal|{cancel_pending_price}|6875|6900|2026-02-07T08:24:00",
        "ticker": "MES",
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
        "message": f"REV|MES|{direction}|Reversal|{price}",
        "ticker": "MES",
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
        "message": f"REV|MES|{direction}|Pinbar|{price}|{cancel_pending_price}|2026-02-10T09:15:00",
        "ticker": "MES",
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


POSITION_CONFIG = PositionSettings(ticker="MES", quantity=1)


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
    Test that FVGREV trades validate extreme distance against profile stop.

    - extreme_delta > profile_stop → trade is skipped (AlertStopExceedsProfileError)
    - extreme_delta <= profile_stop → trade opens with profile stop (never tightened)
    - no profile stop → extreme is used as fallback
    """

    PROFILE = "test_fvgrev_stop"

    @pytest.mark.asyncio
    async def test_fvgrev_no_profile_stop_uses_extreme(self, db_pool, system_config):
        """No profile stop_loss -> use extreme delta as stop."""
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
                ticker="MES",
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
            assert exit_settings["stop_loss"]["price"] == pytest.approx(6905.0), (
                f"Expected 6905.0 (6912-7), got {exit_settings['stop_loss']['price']}"
            )

        finally:
            await _cleanup(db_pool, trade_ids, self.PROFILE)

    @pytest.mark.asyncio
    async def test_fvgrev_extreme_exceeds_profile_stop_skips_trade(self, db_pool, system_config):
        """Profile stop (5pts) < extreme (7pts) -> trade skipped."""
        trade_ids = []
        try:
            await _seed_profile(db_pool, self.PROFILE, PROFILE_SETTINGS_STOP_5)
            service = _make_service(db_pool, system_config, entry_price=6912.0)

            alert = _make_fvgrev_alert(
                direction="bullish", price=6912.0, cancel_pending_price=6905.0
            )

            with pytest.raises(AlertStopExceedsProfileError) as exc_info:
                await service._create_trade(
                    alert_id=uuid4(),
                    alert=alert,
                    account_name="Backtest",
                    ticker="MES",
                    profile_name=self.PROFILE,
                    position_config=POSITION_CONFIG,
                )

            assert exc_info.value.details["extreme_delta"] == pytest.approx(7.0)
            assert exc_info.value.details["profile_stop"] == pytest.approx(5.0)

        finally:
            await _cleanup(db_pool, trade_ids, self.PROFILE)

    @pytest.mark.asyncio
    async def test_fvgrev_extreme_within_profile_uses_profile_stop(self, db_pool, system_config):
        """Extreme (7pts) <= profile stop (15pts) -> trade opens with profile stop (15)."""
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
                ticker="MES",
                profile_name=self.PROFILE,
                position_config=POSITION_CONFIG,
            )
            trade_ids.append(trade["id"])

            row = await db_pool.fetchrow(
                "SELECT exit_settings FROM trades WHERE id = $1", trade["id"]
            )
            exit_settings = _parse_jsonb(row["exit_settings"])
            assert exit_settings["stop_loss"]["price"] == pytest.approx(6897.0), (
                f"Extreme (7) <= profile (15), expected stop price 6897.0 (6912-15), "
                f"got {exit_settings['stop_loss']['price']}"
            )

        finally:
            await _cleanup(db_pool, trade_ids, self.PROFILE)

    @pytest.mark.asyncio
    async def test_fvgrev_extreme_equals_profile_uses_profile_stop(self, db_pool, system_config):
        """Extreme == profile stop -> trade opens with profile stop."""
        trade_ids = []
        try:
            await _seed_profile(db_pool, self.PROFILE, PROFILE_SETTINGS_STOP_20)
            service = _make_service(db_pool, system_config, entry_price=6912.0)

            # cancel_pending_price 20pts away from entry
            alert = _make_fvgrev_alert(
                direction="bullish", price=6912.0, cancel_pending_price=6892.0
            )

            trade = await service._create_trade(
                alert_id=uuid4(),
                alert=alert,
                account_name="Backtest",
                ticker="MES",
                profile_name=self.PROFILE,
                position_config=POSITION_CONFIG,
            )
            trade_ids.append(trade["id"])

            row = await db_pool.fetchrow(
                "SELECT exit_settings FROM trades WHERE id = $1", trade["id"]
            )
            exit_settings = _parse_jsonb(row["exit_settings"])
            assert exit_settings["stop_loss"]["price"] == pytest.approx(6892.0), (
                f"Extreme (20) == profile (20), expected stop price 6892.0 (6912-20), "
                f"got {exit_settings['stop_loss']['price']}"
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
                ticker="MES",
                profile_name=self.PROFILE,
                position_config=POSITION_CONFIG,
            )
            trade_ids.append(trade["id"])

            row = await db_pool.fetchrow(
                "SELECT exit_settings FROM trades WHERE id = $1", trade["id"]
            )
            exit_settings = _parse_jsonb(row["exit_settings"])
            assert exit_settings["stop_loss"]["price"] == pytest.approx(6095.0), (
                f"Expected 6095.0 (6088+7), got {exit_settings['stop_loss']['price']}"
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
                ticker="MES",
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
                ticker="MES",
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

    @pytest.mark.asyncio
    async def test_fvgrev_exceeds_stop_does_not_close_opposing_trade(self, db_pool, system_config):
        """Opposing trade must NOT be closed when FVGREV is rejected by stop check.

        Regression test: previously, _create_trade() closed opposing trades
        via direction_change BEFORE validating the alert stop. A bearish FVGREV
        with stop exceeding profile would close an existing LONG, then skip
        the new SHORT — leaving the trader with no position.
        """
        trade_ids = []
        alert_ids = []
        qual_ids = []
        try:
            await _seed_profile(db_pool, self.PROFILE, PROFILE_SETTINGS_STOP_5)
            service = _make_service(db_pool, system_config, entry_price=6912.0)

            # Seed an existing LONG trade that should survive
            from decimal import Decimal

            existing_alert_id = uuid4()
            existing_qual_id = uuid4()
            existing_trade_id = uuid4()

            await db_pool.execute(
                """
                INSERT INTO trade_alerts (id, ticker, source, direction, price, tv_alert_message)
                VALUES ($1, 'MES', 'REV', 'bullish', $2, 'REV bullish')
                """,
                existing_alert_id,
                Decimal("6900.0"),
            )
            alert_ids.append(existing_alert_id)

            await db_pool.execute(
                """
                INSERT INTO trade_alert_qualifications (id, trade_alert_id)
                VALUES ($1, $2)
                """,
                existing_qual_id,
                existing_alert_id,
            )
            qual_ids.append(existing_qual_id)

            await db_pool.execute(
                """
                INSERT INTO trades (
                    id, ticker, direction, entry_price, trading_account,
                    status, opened_at, trade_alert_qualification_id,
                    exit_settings
                ) VALUES ($1, 'MES', 'long', $2, 'Backtest', 'open', NOW(), $3,
                          '{"stop_loss": {"price": 6895}}')
                """,
                existing_trade_id,
                Decimal("6900.0"),
                existing_qual_id,
            )
            trade_ids.append(existing_trade_id)

            # Bearish FVGREV with extreme (7pts) > profile stop (5pts) → should skip
            alert = _make_fvgrev_alert(
                direction="bearish", price=6912.0, cancel_pending_price=6919.0
            )

            with pytest.raises(AlertStopExceedsProfileError):
                await service._create_trade(
                    alert_id=uuid4(),
                    alert=alert,
                    account_name="Backtest",
                    ticker="MES",
                    profile_name=self.PROFILE,
                    position_config=POSITION_CONFIG,
                )

            # The existing LONG must still be open
            row = await db_pool.fetchrow(
                "SELECT status FROM trades WHERE id = $1", existing_trade_id
            )
            assert row is not None, "Existing trade row must exist"
            assert row["status"] == "open", (
                f"Opposing trade must remain open when FVGREV is rejected, got: {row['status']}"
            )

        finally:
            for tid in trade_ids:
                await db_pool.execute("DELETE FROM trades WHERE id = $1", tid)
            for qid in qual_ids:
                await db_pool.execute("DELETE FROM trade_alert_qualifications WHERE id = $1", qid)
            for aid in alert_ids:
                await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", aid)
            await db_pool.execute("DELETE FROM trading_profiles WHERE name = $1", self.PROFILE)


class TestRevAlertStop:
    """
    Test REV alert stop validation via use_alert_stop profile setting.

    When use_alert_stop is true:
    - extreme_delta > profile_stop → trade skipped
    - extreme_delta <= profile_stop → trade opens with profile stop (never tightened)
    - no profile stop → extreme used as fallback

    When use_alert_stop is false/unset:
    - Profile stop is used as-is, alert metadata ignored for stop calculation
    """

    PROFILE = "test_rev_alert_stop"

    @pytest.mark.asyncio
    async def test_rev_use_alert_stop_extreme_within_profile(self, db_pool, system_config):
        """REV with use_alert_stop=true: extreme (5pts) <= profile (10pts) -> use profile 10."""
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
                ticker="MES",
                profile_name=self.PROFILE,
                position_config=POSITION_CONFIG,
            )
            trade_ids.append(trade["id"])

            row = await db_pool.fetchrow(
                "SELECT exit_settings FROM trades WHERE id = $1", trade["id"]
            )
            exit_settings = _parse_jsonb(row["exit_settings"])
            assert exit_settings is not None
            assert exit_settings["stop_loss"]["price"] == pytest.approx(6040.0), (
                f"Extreme (5) <= profile (10), expected stop price 6040.0 (6050-10), "
                f"got {exit_settings['stop_loss']['price']}"
            )

        finally:
            await _cleanup(db_pool, trade_ids, self.PROFILE)

    @pytest.mark.asyncio
    async def test_rev_use_alert_stop_extreme_exceeds_profile_skips(self, db_pool, system_config):
        """REV with use_alert_stop=true: extreme (12pts) > profile (10pts) -> skipped."""
        trade_ids = []
        try:
            await _seed_profile(db_pool, self.PROFILE, PROFILE_SETTINGS_ALERT_STOP_10)
            service = _make_service(db_pool, system_config, entry_price=6050.0)

            alert = _make_rev_alert_with_stop(
                direction="bullish",
                price=6050.0,
                cancel_pending_price=6038.0,  # 12 pts
            )

            with pytest.raises(AlertStopExceedsProfileError) as exc_info:
                await service._create_trade(
                    alert_id=uuid4(),
                    alert=alert,
                    account_name="Backtest",
                    ticker="MES",
                    profile_name=self.PROFILE,
                    position_config=POSITION_CONFIG,
                )

            assert exc_info.value.details["extreme_delta"] == pytest.approx(12.0)
            assert exc_info.value.details["profile_stop"] == pytest.approx(10.0)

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
                ticker="MES",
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
            assert exit_settings["stop_loss"]["price"] == pytest.approx(6040.0), (
                f"Expected stop price 6040.0 (6050-10, use_alert_stop not set), got {exit_settings['stop_loss']['price']}"
            )

        finally:
            await _cleanup(db_pool, trade_ids, self.PROFILE)

    @pytest.mark.asyncio
    async def test_rev_use_alert_stop_no_profile_stop(self, db_pool, system_config):
        """REV with use_alert_stop=true but no profile stop_loss -> use extreme."""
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
                ticker="MES",
                profile_name=self.PROFILE,
                position_config=POSITION_CONFIG,
            )
            trade_ids.append(trade["id"])

            row = await db_pool.fetchrow(
                "SELECT exit_settings FROM trades WHERE id = $1", trade["id"]
            )
            exit_settings = _parse_jsonb(row["exit_settings"])
            assert exit_settings is not None
            assert exit_settings["stop_loss"]["price"] == pytest.approx(6043.0), (
                f"No profile stop, expected stop price 6043.0 (6050-7), got {exit_settings['stop_loss']['price']}"
            )

        finally:
            await _cleanup(db_pool, trade_ids, self.PROFILE)

    @pytest.mark.asyncio
    async def test_rev_use_alert_stop_bearish(self, db_pool, system_config):
        """Bearish REV with use_alert_stop: extreme (6) <= profile (10) -> use profile 10."""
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
                ticker="MES",
                profile_name=self.PROFILE,
                position_config=POSITION_CONFIG,
            )
            trade_ids.append(trade["id"])

            row = await db_pool.fetchrow(
                "SELECT exit_settings FROM trades WHERE id = $1", trade["id"]
            )
            exit_settings = _parse_jsonb(row["exit_settings"])
            assert exit_settings is not None
            assert exit_settings["stop_loss"]["price"] == pytest.approx(6090.0), (
                f"Bearish extreme (6) <= profile (10), expected stop price 6090.0 (6080+10), "
                f"got {exit_settings['stop_loss']['price']}"
            )

        finally:
            await _cleanup(db_pool, trade_ids, self.PROFILE)
