"""
Integration tests for circuit breaker re-check after direction_change in TradeService._create_trade.

When a new trade alert arrives in the opposite direction, existing trades are closed
(direction_change) before the new trade opens. This can cause realized P&L to jump
past the circuit breaker limit — unrealized gains on the closing trades were masking
realized losses. The re-check after direction_change catches this.

Key scenario (Feb 4, 2026):
  1. Alert subscriber CB check: realized=-$1425, unrealized=+$75 → combined=-$1350 → passes $1500 limit
  2. direction_change closes shorts → realized jumps to -$1650
  3. Without re-check: new trade opens, losses continue to -$4338
  4. With re-check: -$1650 > -$1500 → blocks new trade at 08:30 instead of 10:58

Uses real database (db_pool fixture), real TradeService, real Repositories.
Only mock: price_provider (no live feed in tests), ProfileConfigService (override).
"""

from datetime import datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest

from constants.market import PT_TZ
from context import TimeContext
from repositories import Repositories
from schemas.trading_profiles import PositionSettings, ProfileSettings
from services.trading.trade_service import TradeService
from utils.exceptions import CircuitBreakerBlockedError

PT = PT_TZ


PROFILE_WITH_DLL = {
    "position": {"ticker": "MES", "quantity": 1},
    "qualification": {
        "gates": {},
        "alert_types": {"rev": {"enabled": True}},
    },
    "management": {
        "exit_settings": {"stop_loss": {"initial": 10.0}},
        "max_open_contracts_rth": 3,
        "last_entry_time_during_rth": "12:30",
        "daily_loss_limit": 1500.0,
    },
}

PROFILE_WITHOUT_DLL = {
    "position": {"ticker": "MES", "quantity": 1},
    "qualification": {
        "gates": {},
        "alert_types": {"rev": {"enabled": True}},
    },
    "management": {
        "exit_settings": {"stop_loss": {"initial": 10.0}},
        "max_open_contracts_rth": 3,
        "last_entry_time_during_rth": "12:30",
    },
}


POSITION_CONFIG = PositionSettings(ticker="MES", quantity=1)
EXIT_SETTINGS_CONFIG = {"stop_loss": {"initial": 10.0}}


async def _insert_backtest_run(db_pool, run_id, settings: dict | None = None) -> None:
    """Insert a minimal backtest_runs row to satisfy FK constraints."""
    import json

    config_snapshot = json.dumps(settings) if settings else "{}"
    await db_pool.execute(
        """
        INSERT INTO backtest_runs (id, config_snapshot, date_range_start, date_range_end)
        VALUES ($1, $2::jsonb, $3, $3)
        """,
        run_id,
        config_snapshot,
        datetime(2026, 2, 4).date(),
    )


async def _insert_alert_and_qualification(
    db_pool,
    *,
    ticker: str = "MES",
    source: str = "REV",
    direction: str = "bullish",
    backtest_run_id=None,
) -> UUID:
    """Insert a trade_alert + qualification row, return the qualification ID."""
    alert_id = uuid4()
    qual_id = uuid4()
    await db_pool.execute(
        """
        INSERT INTO trade_alerts (id, ticker, source, bias, tv_alert_message, price)
        VALUES ($1, $2, $3, $4, $5, 6000.0)
        """,
        alert_id,
        ticker,
        source,
        direction,
        f"{source} {direction}",
    )
    await db_pool.execute(
        """
        INSERT INTO trade_alert_qualifications (id, trade_alert_id, backtest_run_id)
        VALUES ($1, $2, $3)
        """,
        qual_id,
        alert_id,
        backtest_run_id,
    )
    return qual_id


async def _insert_trade(
    db_pool,
    *,
    ticker: str = "MES",
    direction: str = "short",
    entry_price: float = 6000.0,
    status: str = "open",
    pnl_points: float | None = None,
    closed_at: datetime | None = None,
    opened_at: datetime | None = None,
    backtest_run_id=None,
    alert_source: str = "REV",
):
    """Insert a trade and return its UUID.

    Creates a trade_alert + qualification chain so the trade has alert_source
    visible through the JOIN used by get_open_trades_by_ticker().
    """
    trade_id = uuid4()
    if opened_at is None:
        opened_at = datetime(2026, 2, 4, 7, 30, tzinfo=PT)

    qual_id = await _insert_alert_and_qualification(
        db_pool,
        ticker=ticker,
        source=alert_source,
        direction="bearish" if direction == "short" else "bullish",
        backtest_run_id=backtest_run_id,
    )

    await db_pool.execute(
        """
        INSERT INTO keryx_trades (
            id, ticker, direction, entry_price, trading_account,
            status, pnl_points, closed_at, opened_at, backtest_run_id,
            exit_settings, trade_alert_qualification_id
        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
        """,
        trade_id,
        ticker,
        direction,
        Decimal(str(entry_price)),
        "Backtest",
        status,
        Decimal(str(pnl_points)) if pnl_points is not None else None,
        closed_at,
        opened_at,
        backtest_run_id,
        '{"stop_loss": {"price": 5900}}',
        qual_id,
    )
    return trade_id


async def _cleanup(db_pool, trade_ids: list, backtest_run_id=None) -> None:
    """Remove test data (trades → qualifications → alerts → backtest_runs)."""
    qual_ids = []
    for tid in trade_ids:
        row = await db_pool.fetchrow(
            "SELECT trade_alert_qualification_id FROM keryx_trades WHERE id = $1", tid
        )
        if row and row["trade_alert_qualification_id"]:
            qual_ids.append(row["trade_alert_qualification_id"])
        await db_pool.execute("DELETE FROM keryx_trades WHERE id = $1", tid)
    for qid in qual_ids:
        alert_row = await db_pool.fetchrow(
            "SELECT trade_alert_id FROM trade_alert_qualifications WHERE id = $1", qid
        )
        await db_pool.execute("DELETE FROM trade_alert_qualifications WHERE id = $1", qid)
        if alert_row and alert_row["trade_alert_id"]:
            await db_pool.execute(
                "DELETE FROM trade_alerts WHERE id = $1", alert_row["trade_alert_id"]
            )
    if backtest_run_id:
        await db_pool.execute("DELETE FROM backtest_runs WHERE id = $1", backtest_run_id)


def _make_service(db_pool, system_config, entry_price: float = 6000.0):
    """Create TradeService with mocked price provider."""
    mock_price = AsyncMock()
    mock_price.get_price = AsyncMock(return_value=entry_price)

    repos = Repositories(db_pool)
    service = TradeService(db_pool, system_config, price_provider=mock_price)
    service.repos = repos
    service.trade_repo = repos.trades
    return service


def _make_alert(direction: str = "bullish") -> dict:
    return {
        "ticker": "MES",
        "source": "REV",
        "message": f"REV {direction}",
        "direction": direction,
        "price": 6000.0,
        "icons": "🔄",
        "metadata": {},
    }


def _make_profile_config_service(settings_dict: dict):
    """Create a mock ProfileConfigService with validated ProfileSettings."""
    settings = ProfileSettings.model_validate(settings_dict)
    svc = MagicMock()
    svc.get_management_settings = AsyncMock(return_value=settings.management)
    svc.get_profile_settings = AsyncMock(return_value=settings)
    return svc


class TestCBRecheckAfterDirectionChange:
    """Integration tests for CB re-check using real DB."""

    @pytest.mark.asyncio
    async def test_blocks_trade_when_post_closure_pnl_exceeds_limit(self, db_pool, system_config):
        """After direction_change closes short, re-check sees realized > limit → block.

        Setup: -$1700 in realized losses (already exceeds $1500 limit). Open short
        provides +$50 unrealized gain. The subscriber CB might pass due to timing,
        but the re-check after direction_change catches the excess.
        After direction_change closes the short (+$50): realized = -$1650 > -$1500 → block.
        """
        bt_run_id = uuid4()
        trade_ids = []

        try:
            await _insert_backtest_run(db_pool, bt_run_id, PROFILE_WITH_DLL)

            tid1 = await _insert_trade(
                db_pool,
                status="closed",
                direction="long",
                entry_price=6000.0,
                pnl_points=-170.0,  # -$850 / 5
                closed_at=datetime(2026, 2, 4, 8, 0, tzinfo=PT),
                backtest_run_id=bt_run_id,
            )
            trade_ids.append(tid1)

            tid2 = await _insert_trade(
                db_pool,
                status="closed",
                direction="long",
                entry_price=6000.0,
                pnl_points=-170.0,  # -$850 / 5
                closed_at=datetime(2026, 2, 4, 8, 15, tzinfo=PT),
                backtest_run_id=bt_run_id,
            )
            trade_ids.append(tid2)

            open_short_id = await _insert_trade(
                db_pool,
                status="open",
                direction="short",
                entry_price=6010.0,
                backtest_run_id=bt_run_id,
            )
            trade_ids.append(open_short_id)

            service = _make_service(db_pool, system_config, entry_price=6000.0)
            tc = TimeContext(
                ticker="MES",
                current_time=datetime(2026, 2, 4, 8, 30, tzinfo=PT),
            )

            pcs = _make_profile_config_service(PROFILE_WITH_DLL)
            with patch(
                "services.trading.trade_service.get_profile_config_service",
                return_value=pcs,
            ):
                with pytest.raises(CircuitBreakerBlockedError) as exc_info:
                    await service._create_trade(
                        alert_id=uuid4(),
                        alert=_make_alert(direction="bullish"),
                        time_context=tc,
                        backtest_run_id=str(bt_run_id),
                        account_name="Backtest",
                        ticker="MES",
                        position_config=POSITION_CONFIG,
                        exit_settings_config=EXIT_SETTINGS_CONFIG,
                    )

            assert exc_info.value.details["daily_loss_limit"] == 1500.0
            assert exc_info.value.details["combined_pnl"] < -1500.0

            row = await db_pool.fetchrow(
                "SELECT status FROM keryx_trades WHERE id = $1", open_short_id
            )
            assert row["status"] == "closed"

            new_trades = await db_pool.fetch(
                "SELECT id FROM keryx_trades WHERE backtest_run_id = $1 AND id NOT IN ($2, $3, $4)",
                bt_run_id,
                tid1,
                tid2,
                open_short_id,
            )
            for t in new_trades:
                trade_ids.append(t["id"])

        finally:
            await _cleanup(db_pool, trade_ids, bt_run_id)

    @pytest.mark.asyncio
    async def test_allows_trade_when_post_closure_pnl_below_limit(self, db_pool, system_config):
        """After direction_change, if P&L is still below limit, trade proceeds."""
        bt_run_id = uuid4()
        trade_ids = []

        try:
            await _insert_backtest_run(db_pool, bt_run_id, PROFILE_WITH_DLL)

            # Moderate loss: $500 (well below $1500 limit)
            tid1 = await _insert_trade(
                db_pool,
                status="closed",
                direction="long",
                entry_price=6000.0,
                pnl_points=-100.0,  # -$500 / 5
                closed_at=datetime(2026, 2, 4, 8, 0, tzinfo=PT),
                backtest_run_id=bt_run_id,
            )
            trade_ids.append(tid1)

            # Open short that will be direction_changed
            open_short_id = await _insert_trade(
                db_pool,
                status="open",
                direction="short",
                entry_price=6000.0,
                backtest_run_id=bt_run_id,
            )
            trade_ids.append(open_short_id)

            service = _make_service(db_pool, system_config, entry_price=6000.0)
            tc = TimeContext(
                ticker="MES",
                current_time=datetime(2026, 2, 4, 8, 30, tzinfo=PT),
            )

            pcs = _make_profile_config_service(PROFILE_WITH_DLL)
            with patch(
                "services.trading.trade_service.get_profile_config_service",
                return_value=pcs,
            ):
                # Should NOT raise CircuitBreakerBlockedError
                trade = await service._create_trade(
                    alert_id=uuid4(),
                    alert=_make_alert(direction="bullish"),
                    time_context=tc,
                    backtest_run_id=str(bt_run_id),
                    account_name="Backtest",
                    ticker="MES",
                    position_config=POSITION_CONFIG,
                    exit_settings_config=EXIT_SETTINGS_CONFIG,
                )

            assert trade is not None
            trade_ids.append(trade["id"])

            # Short was closed by direction_change
            row = await db_pool.fetchrow(
                "SELECT status FROM keryx_trades WHERE id = $1", open_short_id
            )
            assert row["status"] == "closed"

        finally:
            await _cleanup(db_pool, trade_ids, bt_run_id)

    @pytest.mark.asyncio
    async def test_no_recheck_when_no_direction_change(self, db_pool, system_config):
        """When no opposite-direction trades exist, CB re-check is skipped."""
        bt_run_id = uuid4()
        trade_ids = []

        try:
            await _insert_backtest_run(db_pool, bt_run_id, PROFILE_WITH_DLL)

            # No opposite-direction trades — just prior losses
            tid1 = await _insert_trade(
                db_pool,
                status="closed",
                direction="long",
                entry_price=6000.0,
                pnl_points=-100.0,  # -$500 / 5
                closed_at=datetime(2026, 2, 4, 8, 0, tzinfo=PT),
                backtest_run_id=bt_run_id,
            )
            trade_ids.append(tid1)

            service = _make_service(db_pool, system_config, entry_price=6000.0)
            tc = TimeContext(
                ticker="MES",
                current_time=datetime(2026, 2, 4, 8, 30, tzinfo=PT),
            )

            pcs = _make_profile_config_service(PROFILE_WITH_DLL)
            with patch(
                "services.trading.trade_service.get_profile_config_service",
                return_value=pcs,
            ):
                trade = await service._create_trade(
                    alert_id=uuid4(),
                    alert=_make_alert(direction="bullish"),
                    time_context=tc,
                    backtest_run_id=str(bt_run_id),
                    account_name="Backtest",
                    ticker="MES",
                    position_config=POSITION_CONFIG,
                    exit_settings_config=EXIT_SETTINGS_CONFIG,
                )

            assert trade is not None
            trade_ids.append(trade["id"])

        finally:
            await _cleanup(db_pool, trade_ids, bt_run_id)

    @pytest.mark.asyncio
    async def test_no_recheck_when_dll_is_none(self, db_pool, system_config):
        """When daily_loss_limit is None, CB re-check is skipped."""
        bt_run_id = uuid4()
        trade_ids = []

        try:
            await _insert_backtest_run(db_pool, bt_run_id, PROFILE_WITHOUT_DLL)

            # Even with massive losses, no CB when DLL is None
            tid1 = await _insert_trade(
                db_pool,
                status="closed",
                direction="long",
                entry_price=6000.0,
                pnl_points=-1000.0,  # -$5000 / 5
                closed_at=datetime(2026, 2, 4, 8, 0, tzinfo=PT),
                backtest_run_id=bt_run_id,
            )
            trade_ids.append(tid1)

            # Open short for direction_change
            open_short_id = await _insert_trade(
                db_pool,
                status="open",
                direction="short",
                entry_price=6000.0,
                backtest_run_id=bt_run_id,
            )
            trade_ids.append(open_short_id)

            service = _make_service(db_pool, system_config, entry_price=6000.0)
            tc = TimeContext(
                ticker="MES",
                current_time=datetime(2026, 2, 4, 8, 30, tzinfo=PT),
            )

            pcs = _make_profile_config_service(PROFILE_WITHOUT_DLL)
            with patch(
                "services.trading.trade_service.get_profile_config_service",
                return_value=pcs,
            ):
                # Should succeed despite massive losses (DLL is None)
                trade = await service._create_trade(
                    alert_id=uuid4(),
                    alert=_make_alert(direction="bullish"),
                    time_context=tc,
                    backtest_run_id=str(bt_run_id),
                    account_name="Backtest",
                    ticker="MES",
                    position_config=POSITION_CONFIG,
                    exit_settings_config=EXIT_SETTINGS_CONFIG,
                )

            assert trade is not None
            trade_ids.append(trade["id"])

        finally:
            await _cleanup(db_pool, trade_ids, bt_run_id)

    @pytest.mark.asyncio
    async def test_blocks_at_exact_limit(self, db_pool, system_config):
        """CB fires when combined P&L exactly equals negative limit."""
        bt_run_id = uuid4()
        trade_ids = []

        try:
            await _insert_backtest_run(db_pool, bt_run_id, PROFILE_WITH_DLL)

            # Exactly $1500 in losses (matches $1500 limit)
            tid1 = await _insert_trade(
                db_pool,
                status="closed",
                direction="long",
                entry_price=6000.0,
                pnl_points=-300.0,  # -$1500 / 5
                closed_at=datetime(2026, 2, 4, 8, 0, tzinfo=PT),
                backtest_run_id=bt_run_id,
            )
            trade_ids.append(tid1)

            # Open short for direction_change
            open_short_id = await _insert_trade(
                db_pool,
                status="open",
                direction="short",
                entry_price=6000.0,  # At entry = 0 unrealized
                backtest_run_id=bt_run_id,
            )
            trade_ids.append(open_short_id)

            service = _make_service(db_pool, system_config, entry_price=6000.0)
            tc = TimeContext(
                ticker="MES",
                current_time=datetime(2026, 2, 4, 8, 30, tzinfo=PT),
            )

            pcs = _make_profile_config_service(PROFILE_WITH_DLL)
            with patch(
                "services.trading.trade_service.get_profile_config_service",
                return_value=pcs,
            ):
                with pytest.raises(CircuitBreakerBlockedError):
                    await service._create_trade(
                        alert_id=uuid4(),
                        alert=_make_alert(direction="bullish"),
                        time_context=tc,
                        backtest_run_id=str(bt_run_id),
                        account_name="Backtest",
                        ticker="MES",
                        position_config=POSITION_CONFIG,
                        exit_settings_config=EXIT_SETTINGS_CONFIG,
                    )

            # Collect any extra trades
            all_trades = await db_pool.fetch(
                "SELECT id FROM keryx_trades WHERE backtest_run_id = $1", bt_run_id
            )
            for t in all_trades:
                if t["id"] not in trade_ids:
                    trade_ids.append(t["id"])

        finally:
            await _cleanup(db_pool, trade_ids, bt_run_id)


class TestCBRecheckIncludesCarryoverTrades:
    """Tests that the CB re-check includes carryover trade losses.

    Carryover trades (opened yesterday, closed today) must be included in the
    realized P&L calculation. Previously, `opened_after=today_start` was passed
    to `get_daily_realized_pnl()`, which excluded carryover losses. This caused
    trades to open and then immediately close when TradeMonitoringService
    (which correctly includes carryovers) ran the next price tick.
    """

    @pytest.mark.asyncio
    async def test_blocks_when_carryover_loss_pushes_past_limit(self, db_pool, system_config):
        """Carryover trade closed today with a loss must count toward the CB limit.

        Setup:
          - Carryover trade: opened yesterday, closed today with -$1000 realized
          - Today's loss: -$600 realized
          - Total: -$1600 > $1500 limit → should block
        """
        bt_run_id = uuid4()
        trade_ids = []

        try:
            await _insert_backtest_run(db_pool, bt_run_id, PROFILE_WITH_DLL)

            # Carryover trade: opened yesterday, closed today with loss
            tid_carry = await _insert_trade(
                db_pool,
                status="closed",
                direction="long",
                entry_price=6000.0,
                pnl_points=-200.0,  # -$1000 / 5
                opened_at=datetime(2026, 2, 3, 12, 0, tzinfo=PT),
                closed_at=datetime(2026, 2, 4, 7, 0, tzinfo=PT),
                backtest_run_id=bt_run_id,
            )
            trade_ids.append(tid_carry)

            # Today's closed loss
            tid_today = await _insert_trade(
                db_pool,
                status="closed",
                direction="long",
                entry_price=6000.0,
                pnl_points=-120.0,  # -$600 / 5
                closed_at=datetime(2026, 2, 4, 8, 0, tzinfo=PT),
                backtest_run_id=bt_run_id,
            )
            trade_ids.append(tid_today)

            # Open short for direction_change
            open_short_id = await _insert_trade(
                db_pool,
                status="open",
                direction="short",
                entry_price=6000.0,
                backtest_run_id=bt_run_id,
            )
            trade_ids.append(open_short_id)

            service = _make_service(db_pool, system_config, entry_price=6000.0)
            tc = TimeContext(
                ticker="MES",
                current_time=datetime(2026, 2, 4, 8, 30, tzinfo=PT),
            )

            pcs = _make_profile_config_service(PROFILE_WITH_DLL)
            with patch(
                "services.trading.trade_service.get_profile_config_service",
                return_value=pcs,
            ):
                with pytest.raises(CircuitBreakerBlockedError) as exc_info:
                    await service._create_trade(
                        alert_id=uuid4(),
                        alert=_make_alert(direction="bullish"),
                        time_context=tc,
                        backtest_run_id=str(bt_run_id),
                        account_name="Backtest",
                        ticker="MES",
                        position_config=POSITION_CONFIG,
                        exit_settings_config=EXIT_SETTINGS_CONFIG,
                    )

            # Carryover + today = -$1600 > $1500
            assert exc_info.value.details["combined_pnl"] < -1500.0

            all_trades = await db_pool.fetch(
                "SELECT id FROM keryx_trades WHERE backtest_run_id = $1", bt_run_id
            )
            for t in all_trades:
                if t["id"] not in trade_ids:
                    trade_ids.append(t["id"])

        finally:
            await _cleanup(db_pool, trade_ids, bt_run_id)

    @pytest.mark.asyncio
    async def test_allows_when_carryover_profit_offsets_losses(self, db_pool, system_config):
        """Carryover profit should offset today's losses.

        Setup:
          - Carryover trade: opened yesterday, closed today with +$800
          - Today's loss: -$2000 realized
          - Total: -$1200 < $1500 limit → should allow
        """
        bt_run_id = uuid4()
        trade_ids = []

        try:
            await _insert_backtest_run(db_pool, bt_run_id, PROFILE_WITH_DLL)

            # Carryover profit
            tid_carry = await _insert_trade(
                db_pool,
                status="closed",
                direction="long",
                entry_price=6000.0,
                pnl_points=160.0,  # +$800 / 5
                opened_at=datetime(2026, 2, 3, 12, 0, tzinfo=PT),
                closed_at=datetime(2026, 2, 4, 7, 0, tzinfo=PT),
                backtest_run_id=bt_run_id,
            )
            trade_ids.append(tid_carry)

            # Today's loss
            tid_today = await _insert_trade(
                db_pool,
                status="closed",
                direction="long",
                entry_price=6000.0,
                pnl_points=-400.0,  # -$2000 / 5
                closed_at=datetime(2026, 2, 4, 8, 0, tzinfo=PT),
                backtest_run_id=bt_run_id,
            )
            trade_ids.append(tid_today)

            # Open short for direction_change
            open_short_id = await _insert_trade(
                db_pool,
                status="open",
                direction="short",
                entry_price=6000.0,
                backtest_run_id=bt_run_id,
            )
            trade_ids.append(open_short_id)

            service = _make_service(db_pool, system_config, entry_price=6000.0)
            tc = TimeContext(
                ticker="MES",
                current_time=datetime(2026, 2, 4, 8, 30, tzinfo=PT),
            )

            pcs = _make_profile_config_service(PROFILE_WITH_DLL)
            with patch(
                "services.trading.trade_service.get_profile_config_service",
                return_value=pcs,
            ):
                trade = await service._create_trade(
                    alert_id=uuid4(),
                    alert=_make_alert(direction="bullish"),
                    time_context=tc,
                    backtest_run_id=str(bt_run_id),
                    account_name="Backtest",
                    ticker="MES",
                    position_config=POSITION_CONFIG,
                    exit_settings_config=EXIT_SETTINGS_CONFIG,
                )

            # +$800 carryover + -$2000 today = -$1200 < $1500 → allowed
            assert trade is not None
            trade_ids.append(trade["id"])

        finally:
            await _cleanup(db_pool, trade_ids, bt_run_id)


class TestCBBufferBlocksNearLimit:
    """Tests the 10% headroom buffer on the CB re-check.

    When realized P&L is between 90%-100% of the DLL, the trade should be
    blocked even though it hasn't technically hit the limit yet. Without
    this buffer, trades open with almost no headroom and get immediately
    closed by TradeMonitoringService on the first adverse tick.

    Production incident (2026-04-07): realized=-$1978.50, limit=$2000,
    headroom=$21.50 (3.58 MNQ pts). Trade opened, first tick pushed
    combined to -$2049, CB closed it 2.2 seconds later.
    """

    @pytest.mark.asyncio
    async def test_blocks_when_realized_in_buffer_zone(self, db_pool, system_config):
        """Realized at 93% of limit (within 10% buffer) → block.

        DLL=$1500, 90% effective=$1350. Realized=-$1400 → blocked.
        No open trades, no direction change — exercises the buffer
        on the re-check path that was previously unprotected.
        """
        bt_run_id = uuid4()
        trade_ids = []

        try:
            await _insert_backtest_run(db_pool, bt_run_id, PROFILE_WITH_DLL)

            # -$1400 realized: MES multiplier=$5, so -280 pnl_points × $5 = -$1400
            tid1 = await _insert_trade(
                db_pool,
                status="closed",
                direction="long",
                entry_price=6000.0,
                pnl_points=-280.0,
                closed_at=datetime(2026, 2, 4, 8, 0, tzinfo=PT),
                backtest_run_id=bt_run_id,
            )
            trade_ids.append(tid1)

            # Open short for direction_change so the re-check fires
            open_short_id = await _insert_trade(
                db_pool,
                status="open",
                direction="short",
                entry_price=6000.0,
                backtest_run_id=bt_run_id,
            )
            trade_ids.append(open_short_id)

            service = _make_service(db_pool, system_config, entry_price=6000.0)
            tc = TimeContext(
                ticker="MES",
                current_time=datetime(2026, 2, 4, 8, 30, tzinfo=PT),
            )

            pcs = _make_profile_config_service(PROFILE_WITH_DLL)
            with patch(
                "services.trading.trade_service.get_profile_config_service",
                return_value=pcs,
            ):
                with pytest.raises(CircuitBreakerBlockedError):
                    await service._create_trade(
                        alert_id=uuid4(),
                        alert=_make_alert(direction="bullish"),
                        time_context=tc,
                        backtest_run_id=str(bt_run_id),
                        account_name="Backtest",
                        ticker="MES",
                        position_config=POSITION_CONFIG,
                        exit_settings_config=EXIT_SETTINGS_CONFIG,
                    )

            all_trades = await db_pool.fetch(
                "SELECT id FROM keryx_trades WHERE backtest_run_id = $1", bt_run_id
            )
            for t in all_trades:
                if t["id"] not in trade_ids:
                    trade_ids.append(t["id"])

        finally:
            await _cleanup(db_pool, trade_ids, bt_run_id)

    @pytest.mark.asyncio
    async def test_allows_when_realized_below_buffer(self, db_pool, system_config):
        """Realized at 80% of limit (below 90% buffer) → allow.

        DLL=$1500, 90% effective=$1350. Realized=-$1200 → allowed.
        """
        bt_run_id = uuid4()
        trade_ids = []

        try:
            await _insert_backtest_run(db_pool, bt_run_id, PROFILE_WITH_DLL)

            # -$1200 realized: -240 pnl_points × $5 = -$1200
            tid1 = await _insert_trade(
                db_pool,
                status="closed",
                direction="long",
                entry_price=6000.0,
                pnl_points=-240.0,
                closed_at=datetime(2026, 2, 4, 8, 0, tzinfo=PT),
                backtest_run_id=bt_run_id,
            )
            trade_ids.append(tid1)

            # Open short for direction_change
            open_short_id = await _insert_trade(
                db_pool,
                status="open",
                direction="short",
                entry_price=6000.0,
                backtest_run_id=bt_run_id,
            )
            trade_ids.append(open_short_id)

            service = _make_service(db_pool, system_config, entry_price=6000.0)
            tc = TimeContext(
                ticker="MES",
                current_time=datetime(2026, 2, 4, 8, 30, tzinfo=PT),
            )

            pcs = _make_profile_config_service(PROFILE_WITH_DLL)
            with patch(
                "services.trading.trade_service.get_profile_config_service",
                return_value=pcs,
            ):
                trade = await service._create_trade(
                    alert_id=uuid4(),
                    alert=_make_alert(direction="bullish"),
                    time_context=tc,
                    backtest_run_id=str(bt_run_id),
                    account_name="Backtest",
                    ticker="MES",
                    position_config=POSITION_CONFIG,
                    exit_settings_config=EXIT_SETTINGS_CONFIG,
                )

            assert trade is not None
            trade_ids.append(trade["id"])

        finally:
            await _cleanup(db_pool, trade_ids, bt_run_id)


class TestCBRecheckCallerHandling:
    """Test that create_market_order_for_trade_alert catches CircuitBreakerBlockedError."""

    @pytest.mark.asyncio
    async def test_returns_blocked_result(self, db_pool, system_config):
        """create_market_order_for_trade_alert catches CB error and returns proper result dict."""
        service = _make_service(db_pool, system_config)
        service._create_trade = AsyncMock(side_effect=CircuitBreakerBlockedError(-1650.0, 1500.0))

        alert_id = uuid4()
        result = await service.create_market_order_for_trade_alert(
            alert_id=alert_id,
            alert=_make_alert(),
        )

        assert result["action"] == "skip"
        assert result["alert_id"] == str(alert_id)
