"""
Integration tests for FVGREV and REV stop loss derivation.

Verifies that:
- FVGREV trades validate extreme distance against profile stop:
  - If extreme_delta > profile_stop → trade is skipped (AlertStopExceedsProfileError)
  - If extreme_delta <= profile_stop → trade opens with profile stop (never tightened)
  - If no profile stop → extreme is used as fallback
- REV trades with use_alert_stop: true follow the same logic.
- REV trades without use_alert_stop use profile stop as-is.
- FVGREV limit order on stop-exceeds: cascading fib retracement creates pending trade.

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


# =============================================================================
# FVGREV Limit Order on Stop-Exceeds-Profile
# =============================================================================

# Profile with stop = 60pts and fvgrev_limit_order enabled
PROFILE_SETTINGS_FVGREV_LIMIT = {
    "position": {"ticker": "MES", "quantity": 1},
    "qualification": {
        "gates": {},
        "alert_types": {"rev": {"enabled": True}},
    },
    "management": {
        "exit_settings": {
            "stop_loss": {"initial": 60.0},
            "fvgrev_limit_order": {
                "enabled": True,
                "retracement_levels": [0.618, 0.786],
                "stop_buffer_pts": 15.0,
            },
        },
        "max_open_contracts_rth": 1,
        "last_entry_time_during_rth": "12:30",
    },
}

# Same as above but fvgrev_limit_order disabled
PROFILE_SETTINGS_FVGREV_LIMIT_DISABLED = {
    "position": {"ticker": "MES", "quantity": 1},
    "qualification": {
        "gates": {},
        "alert_types": {"rev": {"enabled": True}},
    },
    "management": {
        "exit_settings": {
            "stop_loss": {"initial": 60.0},
            "fvgrev_limit_order": {
                "enabled": False,
            },
        },
        "max_open_contracts_rth": 1,
        "last_entry_time_during_rth": "12:30",
    },
}


def _setup_profile_config(db_pool, system_config, profile_name: str):
    """Set up a real ProfileConfigService pointing at the test profile."""
    from services.profile_config import ProfileConfigService, set_profile_config_service

    pcs = ProfileConfigService(db_pool, system_config)
    pcs.invalidate_cache()
    set_profile_config_service(pcs)
    return pcs


async def _seed_alert_and_qual(db_pool, alert_id, qual_id, alert: dict) -> None:
    """Insert trade_alert and qualification rows (FK requirements for trades)."""
    from decimal import Decimal

    await db_pool.execute(
        """INSERT INTO trade_alerts (id, ticker, source, direction, price, tv_alert_message, metadata)
           VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb)""",
        alert_id,
        alert.get("ticker", "MES"),
        alert.get("source", "FVGREV"),
        alert.get("direction", "bullish"),
        Decimal(str(alert.get("price", 0))),
        alert.get("message", ""),
        json.dumps(alert.get("metadata")) if alert.get("metadata") else None,
    )
    await db_pool.execute(
        """INSERT INTO trade_alert_qualifications (id, trade_alert_id, qualification_details)
           VALUES ($1, $2, '{"action": "trade"}'::jsonb)""",
        qual_id,
        alert_id,
    )


async def _cleanup_limit_test(db_pool, trade_ids, alert_id, profile_name) -> None:
    """Clean up all test data for limit order tests."""
    from services.profile_config import set_profile_config_service

    for tid in trade_ids:
        await db_pool.execute("DELETE FROM trades WHERE id = $1", tid)
    await db_pool.execute(
        "DELETE FROM trade_alert_qualifications WHERE trade_alert_id = $1", alert_id
    )
    await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", alert_id)
    await db_pool.execute("DELETE FROM trading_profiles WHERE name = $1", profile_name)
    set_profile_config_service(None)  # type: ignore[arg-type]


class TestFVGREVLimitOrderOnStopExceeds:
    """
    Integration tests for FVGREV pending limit order when stop exceeds profile.

    Tests the full flow through open_trade_from_qualified_alert():
    FVGREV alert → _create_trade raises AlertStopExceedsProfileError
    → _try_fvgrev_limit_order → cascading fib → create_pending_trade → DB row.

    Verifies:
    - Pending trade has correct limit_price, cancel_pending_price, stop, status
    - fvgrev_retracement_level stored in exit_settings JSONB
    - Config disabled → falls back to skip
    - REV alerts not affected (only FVGREV)
    - No fib fits → skip
    - Bearish direction
    - Exception carries cancel_pending_price for the catch site
    """

    PROFILE = "test_fvgrev_limit"

    @pytest.mark.asyncio
    async def test_stop_exceeds_creates_pending_at_618_fib(self, db_pool, system_config):
        """Mar 23 scenario: 98.75pt range, 60pt profile → pending at 0.618 retrace.

        Verifies full database state: status, limit_price, cancel_pending_price,
        stop_loss.price in exit_settings, fvgrev_retracement_level, approval_required.
        """
        trade_ids = []
        alert_id = uuid4()
        qual_id = uuid4()
        try:
            await _seed_profile(db_pool, self.PROFILE, PROFILE_SETTINGS_FVGREV_LIMIT)
            await db_pool.execute(
                "UPDATE trading_profiles SET is_active = true WHERE name = $1",
                self.PROFILE,
            )
            _setup_profile_config(db_pool, system_config, self.PROFILE)

            service = _make_service(db_pool, system_config, entry_price=24403.75)

            alert = _make_fvgrev_alert(
                direction="bullish",
                price=24403.75,
                cancel_pending_price=24305.0,  # 98.75pt range > 60pt stop
            )
            await _seed_alert_and_qual(db_pool, alert_id, qual_id, alert)

            result = await service.open_trade_from_qualified_alert(
                alert_id=alert_id,
                alert=alert,
                trade_alert_qualification_id=qual_id,
                account_name="Backtest",
                position_config=POSITION_CONFIG,
                profile_name=self.PROFILE,
            )

            assert result["action"] == "pending_limit", (
                f"Expected pending_limit, got {result['action']}. "
                f"Reason: {result.get('reason', 'N/A')}"
            )
            assert result["retracement_level"] == 0.618
            trade_ids.append(result["trade"]["id"])

            # Verify full database state
            row = await db_pool.fetchrow(
                "SELECT status, limit_price, cancel_pending_price, exit_settings, "
                "approval_required, direction, ticker "
                "FROM trades WHERE id = $1",
                result["trade"]["id"],
            )
            assert row is not None, "Pending trade must exist in database"
            assert row["status"] == "pending"
            assert row["approval_required"] is False
            assert row["direction"] == "bullish"
            assert row["ticker"] == "MES"

            # Limit price: 24403.75 - 0.618 * 98.75 ≈ 24342.74
            expected_limit = 24403.75 - 0.618 * 98.75
            assert float(row["limit_price"]) == pytest.approx(expected_limit, abs=0.01), (
                f"Limit price should be 0.618 retrace (~{expected_limit:.2f}), "
                f"got {row['limit_price']}"
            )

            # Cancel pending price = extreme (invalidates if price breaks through)
            assert float(row["cancel_pending_price"]) == pytest.approx(24305.0), (
                f"cancel_pending_price should be extreme (24305), got {row['cancel_pending_price']}"
            )

            # Exit settings: stop and retracement level
            exit_settings = _parse_jsonb(row["exit_settings"])
            assert exit_settings is not None

            # Stop: extreme - buffer = 24305 - 15 = 24290
            assert exit_settings["stop_loss"]["price"] == pytest.approx(24290.0, abs=0.01), (
                f"Stop should be extreme - buffer (24290), "
                f"got {exit_settings['stop_loss']['price']}"
            )

            # Verify required stop distance is within profile limit
            required_stop = abs(expected_limit - 24290.0)
            assert required_stop <= 60.0, (
                f"Required stop ({required_stop:.1f}) must be <= profile stop (60)"
            )

            # Retracement level stored for UI badge
            assert exit_settings.get("fvgrev_retracement_level") == 0.618, (
                f"fvgrev_retracement_level should be 0.618, "
                f"got {exit_settings.get('fvgrev_retracement_level')}"
            )

        finally:
            await _cleanup_limit_test(db_pool, trade_ids, alert_id, self.PROFILE)

    @pytest.mark.asyncio
    async def test_large_range_falls_through_to_786_fib(self, db_pool, system_config):
        """200pt range: 0.618 required_stop=91.4 > 60, falls to 0.786 (required=57.8)."""
        trade_ids = []
        alert_id = uuid4()
        qual_id = uuid4()
        try:
            await _seed_profile(db_pool, self.PROFILE, PROFILE_SETTINGS_FVGREV_LIMIT)
            await db_pool.execute(
                "UPDATE trading_profiles SET is_active = true WHERE name = $1",
                self.PROFILE,
            )
            _setup_profile_config(db_pool, system_config, self.PROFILE)
            service = _make_service(db_pool, system_config, entry_price=24500.0)

            alert = _make_fvgrev_alert(
                direction="bullish",
                price=24500.0,
                cancel_pending_price=24300.0,  # 200pt range
            )
            await _seed_alert_and_qual(db_pool, alert_id, qual_id, alert)

            result = await service.open_trade_from_qualified_alert(
                alert_id=alert_id,
                alert=alert,
                trade_alert_qualification_id=qual_id,
                account_name="Backtest",
                position_config=POSITION_CONFIG,
                profile_name=self.PROFILE,
            )

            assert result["action"] == "pending_limit"
            assert result["retracement_level"] == 0.786
            trade_ids.append(result["trade"]["id"])

            row = await db_pool.fetchrow(
                "SELECT limit_price, exit_settings FROM trades WHERE id = $1",
                result["trade"]["id"],
            )
            # 0.786 retrace: 24500 - 0.786 * 200 = 24342.8
            expected_limit = 24500.0 - 0.786 * 200.0
            assert float(row["limit_price"]) == pytest.approx(expected_limit, abs=0.1)

            exit_settings = _parse_jsonb(row["exit_settings"])
            # Stop: 24300 - 15 = 24285
            assert exit_settings["stop_loss"]["price"] == pytest.approx(24285.0, abs=0.1)
            assert exit_settings.get("fvgrev_retracement_level") == 0.786

            # Verify the required stop is within profile limit
            required_stop = abs(expected_limit - 24285.0)
            assert required_stop <= 60.0, (
                f"Required stop ({required_stop:.1f}) must be <= profile stop (60)"
            )

        finally:
            await _cleanup_limit_test(db_pool, trade_ids, alert_id, self.PROFILE)

    @pytest.mark.asyncio
    async def test_extreme_range_skips_when_no_fib_fits(self, db_pool, system_config):
        """250pt range: 0.618→110.5pts, 0.786→68.5pts, both > 60 → skip."""
        alert_id = uuid4()
        qual_id = uuid4()
        try:
            await _seed_profile(db_pool, self.PROFILE, PROFILE_SETTINGS_FVGREV_LIMIT)
            await db_pool.execute(
                "UPDATE trading_profiles SET is_active = true WHERE name = $1",
                self.PROFILE,
            )
            _setup_profile_config(db_pool, system_config, self.PROFILE)
            service = _make_service(db_pool, system_config, entry_price=24550.0)

            alert = _make_fvgrev_alert(
                direction="bullish",
                price=24550.0,
                cancel_pending_price=24300.0,  # 250pt range
            )
            await _seed_alert_and_qual(db_pool, alert_id, qual_id, alert)

            result = await service.open_trade_from_qualified_alert(
                alert_id=alert_id,
                alert=alert,
                trade_alert_qualification_id=qual_id,
                account_name="Backtest",
                position_config=POSITION_CONFIG,
                profile_name=self.PROFILE,
            )

            assert result["action"] == "skip", (
                f"Expected skip for 250pt range, got {result['action']}"
            )
            assert "exceeds profile stop" in result.get("reason", "")

            # Verify NO trade was created
            count = await db_pool.fetchval(
                "SELECT COUNT(*) FROM trades WHERE trade_alert_qualification_id = $1",
                qual_id,
            )
            assert count == 0, "No trade should be created when no fib level fits"

        finally:
            await _cleanup_limit_test(db_pool, [], alert_id, self.PROFILE)

    @pytest.mark.asyncio
    async def test_config_disabled_falls_through_to_skip(self, db_pool, system_config):
        """fvgrev_limit_order.enabled=false → stop-exceeds still skips (existing behavior)."""
        alert_id = uuid4()
        qual_id = uuid4()
        try:
            await _seed_profile(db_pool, self.PROFILE, PROFILE_SETTINGS_FVGREV_LIMIT_DISABLED)
            await db_pool.execute(
                "UPDATE trading_profiles SET is_active = true WHERE name = $1",
                self.PROFILE,
            )
            _setup_profile_config(db_pool, system_config, self.PROFILE)
            service = _make_service(db_pool, system_config, entry_price=24403.75)

            alert = _make_fvgrev_alert(
                direction="bullish",
                price=24403.75,
                cancel_pending_price=24305.0,
            )
            await _seed_alert_and_qual(db_pool, alert_id, qual_id, alert)

            result = await service.open_trade_from_qualified_alert(
                alert_id=alert_id,
                alert=alert,
                trade_alert_qualification_id=qual_id,
                account_name="Backtest",
                position_config=POSITION_CONFIG,
                profile_name=self.PROFILE,
            )

            assert result["action"] == "skip", (
                f"Expected skip when config disabled, got {result['action']}"
            )

        finally:
            await _cleanup_limit_test(db_pool, [], alert_id, self.PROFILE)

    @pytest.mark.asyncio
    async def test_rev_alert_not_affected_by_fvgrev_limit_order(self, db_pool, system_config):
        """REV alerts with stop-exceeds should still skip — FVGREV limit is FVGREV-only."""
        alert_id = uuid4()
        qual_id = uuid4()
        try:
            # Profile: fvgrev_limit_order enabled + use_alert_stop for REV
            settings = json.loads(json.dumps(PROFILE_SETTINGS_FVGREV_LIMIT))
            settings["management"]["exit_settings"]["use_alert_stop"] = True
            await _seed_profile(db_pool, self.PROFILE, settings)
            await db_pool.execute(
                "UPDATE trading_profiles SET is_active = true WHERE name = $1",
                self.PROFILE,
            )
            _setup_profile_config(db_pool, system_config, self.PROFILE)
            service = _make_service(db_pool, system_config, entry_price=24403.75)

            alert = _make_rev_alert_with_stop(
                direction="bullish",
                price=24403.75,
                cancel_pending_price=24305.0,  # 98.75 > 60
            )
            await _seed_alert_and_qual(db_pool, alert_id, qual_id, alert)

            result = await service.open_trade_from_qualified_alert(
                alert_id=alert_id,
                alert=alert,
                trade_alert_qualification_id=qual_id,
                account_name="Backtest",
                position_config=POSITION_CONFIG,
                profile_name=self.PROFILE,
            )

            assert result["action"] == "skip", (
                f"REV should skip (not pending_limit), got {result['action']}"
            )

        finally:
            await _cleanup_limit_test(db_pool, [], alert_id, self.PROFILE)

    @pytest.mark.asyncio
    async def test_bearish_fvgrev_limit_order(self, db_pool, system_config):
        """Bearish FVGREV: limit retraces UP, stop above extreme + buffer."""
        trade_ids = []
        alert_id = uuid4()
        qual_id = uuid4()
        try:
            await _seed_profile(db_pool, self.PROFILE, PROFILE_SETTINGS_FVGREV_LIMIT)
            await db_pool.execute(
                "UPDATE trading_profiles SET is_active = true WHERE name = $1",
                self.PROFILE,
            )
            _setup_profile_config(db_pool, system_config, self.PROFILE)
            service = _make_service(db_pool, system_config, entry_price=24300.0)

            alert = _make_fvgrev_alert(
                direction="bearish",
                price=24300.0,
                cancel_pending_price=24400.0,  # 100pt range, extreme ABOVE entry
            )
            await _seed_alert_and_qual(db_pool, alert_id, qual_id, alert)

            result = await service.open_trade_from_qualified_alert(
                alert_id=alert_id,
                alert=alert,
                trade_alert_qualification_id=qual_id,
                account_name="Backtest",
                position_config=POSITION_CONFIG,
                profile_name=self.PROFILE,
            )

            assert result["action"] == "pending_limit"
            assert result["retracement_level"] == 0.618
            trade_ids.append(result["trade"]["id"])

            row = await db_pool.fetchrow(
                "SELECT limit_price, cancel_pending_price, exit_settings FROM trades WHERE id = $1",
                result["trade"]["id"],
            )

            # Bearish: limit retraces UP: 24300 + 0.618 * 100 = 24361.8
            expected_limit = 24300.0 + 0.618 * 100.0
            assert float(row["limit_price"]) == pytest.approx(expected_limit, abs=0.1)

            # Cancel at extreme above
            assert float(row["cancel_pending_price"]) == pytest.approx(24400.0)

            # Stop: extreme + buffer = 24400 + 15 = 24415
            exit_settings = _parse_jsonb(row["exit_settings"])
            assert exit_settings["stop_loss"]["price"] == pytest.approx(24415.0, abs=0.1), (
                f"Bearish stop should be extreme + buffer (24415), "
                f"got {exit_settings['stop_loss']['price']}"
            )

        finally:
            await _cleanup_limit_test(db_pool, trade_ids, alert_id, self.PROFILE)

    @pytest.mark.asyncio
    async def test_exception_carries_cancel_pending_price(self, db_pool, system_config):
        """AlertStopExceedsProfileError must include cancel_pending_price in details.

        This field is essential for _try_fvgrev_limit_order to compute fib entries.
        """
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

            assert "cancel_pending_price" in exc_info.value.details, (
                "AlertStopExceedsProfileError must carry cancel_pending_price "
                "for the fib retracement catch site"
            )
            assert exc_info.value.details["cancel_pending_price"] == pytest.approx(6905.0)

        finally:
            await db_pool.execute("DELETE FROM trading_profiles WHERE name = $1", self.PROFILE)
