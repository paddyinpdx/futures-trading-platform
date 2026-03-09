"""
Integration tests for source-family-aware direction change closing.

When `only_close_rev_on_dir_change` is enabled (default), a direction change
only closes existing trades from the same source family:
- REV/REVM are one family
- FVGREV, MAC, ORB, HLS are each their own family

Example: A new REV long arrives. There are open short trades from REV and FVGREV.
With the setting enabled, only the REV short is closed. The FVGREV short survives.

Uses real database (db_pool fixture), real TradeService.
Only mock: price_provider, ProfileConfigService.
"""

import json
from datetime import datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from constants.market import PT_TZ
from context import TimeContext
from repositories import Repositories
from schemas.trading_profiles import PositionSettings, ProfileSettings
from services.trading.trade_service import TradeService

PT = PT_TZ


def _profile_settings(only_close_rev: bool = True) -> dict:
    return {
        "position": {"ticker": "MES", "quantity": 1},
        "qualification": {
            "gates": {},
            "alert_types": {"rev": {"enabled": True}, "fvgrev": {"enabled": True}},
        },
        "management": {
            "exit_settings": {"stop_loss": {"initial": 10.0}},
            "max_open_contracts_rth": 5,
            "last_entry_time_during_rth": "12:30",
            "only_close_rev_on_dir_change": only_close_rev,
        },
    }


POSITION_CONFIG = PositionSettings(ticker="MES", quantity=1)
EXIT_SETTINGS_CONFIG = {"stop_loss": {"initial": 10.0}}


async def _insert_backtest_run(db_pool, run_id, settings: dict) -> None:
    """Insert a minimal backtest_runs row to satisfy FK constraints."""
    import json

    await db_pool.execute(
        """
        INSERT INTO backtest_runs (id, config_snapshot, date_range_start, date_range_end)
        VALUES ($1, $2::jsonb, $3, $3)
        """,
        run_id,
        json.dumps(settings),
        datetime(2026, 2, 10).date(),
    )


async def _insert_trade_with_source(
    db_pool,
    *,
    source: str,
    direction: str = "short",
    entry_price: float = 6000.0,
    backtest_run_id,
    opened_at: datetime | None = None,
):
    """Insert an open trade linked to a trade_alert of the given source.

    Creates the full chain: trade_alert → trade_alert_qualification → trade.
    Returns (trade_id, alert_id, qualification_id) for cleanup.
    """
    alert_id = uuid4()
    qual_id = uuid4()
    trade_id = uuid4()
    if opened_at is None:
        opened_at = datetime(2026, 2, 10, 7, 30, tzinfo=PT)

    # Insert trade_alert
    await db_pool.execute(
        """
        INSERT INTO trade_alerts (id, ticker, source, direction, price, message, created_at)
        VALUES ($1, 'MES', $2, $3, $4, $5, $6)
        """,
        alert_id,
        source,
        "bearish" if direction in ("short", "bearish") else "bullish",
        Decimal(str(entry_price)),
        f"{source} test alert",
        opened_at,
    )

    # Insert trade_alert_qualification
    await db_pool.execute(
        """
        INSERT INTO trade_alert_qualifications (id, trade_alert_id, qualified, profile_name)
        VALUES ($1, $2, true, 'TEST')
        """,
        qual_id,
        alert_id,
    )

    # Insert trade
    await db_pool.execute(
        """
        INSERT INTO trades (
            id, ticker, direction, entry_price, trading_account,
            status, opened_at, backtest_run_id,
            trade_alert_qualification_id, exit_settings
        ) VALUES ($1, 'MES', $2, $3, 'Backtest', 'open', $4, $5, $6, $7)
        """,
        trade_id,
        "short" if direction in ("short", "bearish") else "long",
        Decimal(str(entry_price)),
        opened_at,
        backtest_run_id,
        qual_id,
        json.dumps(
            {
                "stop_loss": {
                    "price": entry_price + 10
                    if direction in ("short", "bearish")
                    else entry_price - 10
                }
            }
        ),
    )
    return trade_id, alert_id, qual_id


async def _cleanup(db_pool, trade_ids, alert_ids, qual_ids, backtest_run_id) -> None:
    """Remove test data in correct FK order."""
    for tid in trade_ids:
        await db_pool.execute("DELETE FROM trades WHERE id = $1", tid)
    for qid in qual_ids:
        await db_pool.execute("DELETE FROM trade_alert_qualifications WHERE id = $1", qid)
    for aid in alert_ids:
        await db_pool.execute("DELETE FROM trade_alerts WHERE id = $1", aid)
    if backtest_run_id:
        await db_pool.execute("DELETE FROM backtest_runs WHERE id = $1", backtest_run_id)


def _make_service(db_pool, system_config, entry_price: float = 6000.0):
    mock_price = AsyncMock()
    mock_price.get_price = AsyncMock(return_value=entry_price)
    repos = Repositories(db_pool)
    service = TradeService(db_pool, system_config, price_provider=mock_price)
    service.repos = repos
    service.trade_repo = repos.trades
    return service


def _make_alert(source: str, direction: str = "bullish") -> dict:
    return {
        "ticker": "MES",
        "source": source,
        "message": f"{source} {direction}",
        "direction": direction,
        "price": 6000.0,
        "icons": "🔄",
        "metadata": {},
    }


def _make_profile_config_service(settings_dict: dict):
    settings = ProfileSettings.model_validate(settings_dict)
    svc = MagicMock()
    svc.get_management_settings = AsyncMock(return_value=settings.management)
    svc.get_profile_settings = AsyncMock(return_value=settings)
    return svc


class TestSourceFamilyDirectionChange:
    """Tests for only_close_rev_on_dir_change behavior."""

    @pytest.mark.asyncio
    async def test_same_source_closes_opposite_trade(self, db_pool, system_config):
        """REV long closes existing REV short (same family)."""
        bt_run_id = uuid4()
        trade_ids, alert_ids, qual_ids = [], [], []

        try:
            settings = _profile_settings(only_close_rev=True)
            await _insert_backtest_run(db_pool, bt_run_id, settings)

            tid, aid, qid = await _insert_trade_with_source(
                db_pool, source="REV", direction="short", backtest_run_id=bt_run_id
            )
            trade_ids.append(tid)
            alert_ids.append(aid)
            qual_ids.append(qid)

            service = _make_service(db_pool, system_config)
            tc = TimeContext(
                ticker="MES",
                current_time=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            )

            pcs = _make_profile_config_service(settings)
            with patch(
                "services.trading.trade_service.get_profile_config_service",
                return_value=pcs,
            ):
                trade = await service._create_trade(
                    alert_id=uuid4(),
                    alert=_make_alert("REV", "bullish"),
                    time_context=tc,
                    backtest_run_id=str(bt_run_id),
                    account_name="Backtest",
                    ticker="MES",
                    position_config=POSITION_CONFIG,
                    exit_settings_config=EXIT_SETTINGS_CONFIG,
                )

            trade_ids.append(trade["id"])

            # The REV short should be closed
            row = await db_pool.fetchrow("SELECT status FROM trades WHERE id = $1", tid)
            assert row["status"] == "closed", (
                "REV short should be closed by REV long direction change"
            )

        finally:
            # Collect any extra trades created
            all_trades = await db_pool.fetch(
                "SELECT id FROM trades WHERE backtest_run_id = $1", bt_run_id
            )
            for t in all_trades:
                if t["id"] not in trade_ids:
                    trade_ids.append(t["id"])
            await _cleanup(db_pool, trade_ids, alert_ids, qual_ids, bt_run_id)

    @pytest.mark.asyncio
    async def test_different_source_preserves_opposite_trade(self, db_pool, system_config):
        """REV long does NOT close existing FVGREV short (different family)."""
        bt_run_id = uuid4()
        trade_ids, alert_ids, qual_ids = [], [], []

        try:
            settings = _profile_settings(only_close_rev=True)
            await _insert_backtest_run(db_pool, bt_run_id, settings)

            tid, aid, qid = await _insert_trade_with_source(
                db_pool, source="FVGREV", direction="short", backtest_run_id=bt_run_id
            )
            trade_ids.append(tid)
            alert_ids.append(aid)
            qual_ids.append(qid)

            service = _make_service(db_pool, system_config)
            tc = TimeContext(
                ticker="MES",
                current_time=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            )

            pcs = _make_profile_config_service(settings)
            with patch(
                "services.trading.trade_service.get_profile_config_service",
                return_value=pcs,
            ):
                trade = await service._create_trade(
                    alert_id=uuid4(),
                    alert=_make_alert("REV", "bullish"),
                    time_context=tc,
                    backtest_run_id=str(bt_run_id),
                    account_name="Backtest",
                    ticker="MES",
                    position_config=POSITION_CONFIG,
                    exit_settings_config=EXIT_SETTINGS_CONFIG,
                )

            trade_ids.append(trade["id"])

            # The FVGREV short should survive
            row = await db_pool.fetchrow("SELECT status FROM trades WHERE id = $1", tid)
            assert row["status"] == "open", (
                "FVGREV short should NOT be closed by REV direction change"
            )

        finally:
            all_trades = await db_pool.fetch(
                "SELECT id FROM trades WHERE backtest_run_id = $1", bt_run_id
            )
            for t in all_trades:
                if t["id"] not in trade_ids:
                    trade_ids.append(t["id"])
            await _cleanup(db_pool, trade_ids, alert_ids, qual_ids, bt_run_id)

    @pytest.mark.asyncio
    async def test_setting_disabled_closes_all_opposite_trades(self, db_pool, system_config):
        """With only_close_rev_on_dir_change=False, REV long closes FVGREV short too."""
        bt_run_id = uuid4()
        trade_ids, alert_ids, qual_ids = [], [], []

        try:
            settings = _profile_settings(only_close_rev=False)
            await _insert_backtest_run(db_pool, bt_run_id, settings)

            # FVGREV short
            tid_fvg, aid_fvg, qid_fvg = await _insert_trade_with_source(
                db_pool, source="FVGREV", direction="short", backtest_run_id=bt_run_id
            )
            trade_ids.append(tid_fvg)
            alert_ids.append(aid_fvg)
            qual_ids.append(qid_fvg)

            # REV short
            tid_rev, aid_rev, qid_rev = await _insert_trade_with_source(
                db_pool,
                source="REV",
                direction="short",
                backtest_run_id=bt_run_id,
                opened_at=datetime(2026, 2, 10, 7, 35, tzinfo=PT),
            )
            trade_ids.append(tid_rev)
            alert_ids.append(aid_rev)
            qual_ids.append(qid_rev)

            service = _make_service(db_pool, system_config)
            tc = TimeContext(
                ticker="MES",
                current_time=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            )

            pcs = _make_profile_config_service(settings)
            with patch(
                "services.trading.trade_service.get_profile_config_service",
                return_value=pcs,
            ):
                trade = await service._create_trade(
                    alert_id=uuid4(),
                    alert=_make_alert("REV", "bullish"),
                    time_context=tc,
                    backtest_run_id=str(bt_run_id),
                    account_name="Backtest",
                    ticker="MES",
                    position_config=POSITION_CONFIG,
                    exit_settings_config=EXIT_SETTINGS_CONFIG,
                )

            trade_ids.append(trade["id"])

            # Both shorts should be closed
            row_fvg = await db_pool.fetchrow("SELECT status FROM trades WHERE id = $1", tid_fvg)
            assert row_fvg["status"] == "closed", (
                "FVGREV short should be closed when setting is disabled"
            )

            row_rev = await db_pool.fetchrow("SELECT status FROM trades WHERE id = $1", tid_rev)
            assert row_rev["status"] == "closed", (
                "REV short should be closed when setting is disabled"
            )

        finally:
            all_trades = await db_pool.fetch(
                "SELECT id FROM trades WHERE backtest_run_id = $1", bt_run_id
            )
            for t in all_trades:
                if t["id"] not in trade_ids:
                    trade_ids.append(t["id"])
            await _cleanup(db_pool, trade_ids, alert_ids, qual_ids, bt_run_id)

    @pytest.mark.asyncio
    async def test_rev_revm_are_same_family(self, db_pool, system_config):
        """REVM long closes REV short (same family: REV/REVM)."""
        bt_run_id = uuid4()
        trade_ids, alert_ids, qual_ids = [], [], []

        try:
            settings = _profile_settings(only_close_rev=True)
            await _insert_backtest_run(db_pool, bt_run_id, settings)

            tid, aid, qid = await _insert_trade_with_source(
                db_pool, source="REV", direction="short", backtest_run_id=bt_run_id
            )
            trade_ids.append(tid)
            alert_ids.append(aid)
            qual_ids.append(qid)

            service = _make_service(db_pool, system_config)
            tc = TimeContext(
                ticker="MES",
                current_time=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            )

            pcs = _make_profile_config_service(settings)
            with patch(
                "services.trading.trade_service.get_profile_config_service",
                return_value=pcs,
            ):
                trade = await service._create_trade(
                    alert_id=uuid4(),
                    alert=_make_alert("REVM", "bullish"),
                    time_context=tc,
                    backtest_run_id=str(bt_run_id),
                    account_name="Backtest",
                    ticker="MES",
                    position_config=POSITION_CONFIG,
                    exit_settings_config=EXIT_SETTINGS_CONFIG,
                )

            trade_ids.append(trade["id"])

            # REV short should be closed by REVM (same family)
            row = await db_pool.fetchrow("SELECT status FROM trades WHERE id = $1", tid)
            assert row["status"] == "closed", (
                "REV short should be closed by REVM (same source family)"
            )

        finally:
            all_trades = await db_pool.fetch(
                "SELECT id FROM trades WHERE backtest_run_id = $1", bt_run_id
            )
            for t in all_trades:
                if t["id"] not in trade_ids:
                    trade_ids.append(t["id"])
            await _cleanup(db_pool, trade_ids, alert_ids, qual_ids, bt_run_id)

    @pytest.mark.asyncio
    async def test_mixed_sources_only_closes_matching_family(self, db_pool, system_config):
        """REV long with mixed shorts: closes REV short, preserves FVGREV short."""
        bt_run_id = uuid4()
        trade_ids, alert_ids, qual_ids = [], [], []

        try:
            settings = _profile_settings(only_close_rev=True)
            await _insert_backtest_run(db_pool, bt_run_id, settings)

            # REV short — should be closed
            tid_rev, aid_rev, qid_rev = await _insert_trade_with_source(
                db_pool, source="REV", direction="short", backtest_run_id=bt_run_id
            )
            trade_ids.append(tid_rev)
            alert_ids.append(aid_rev)
            qual_ids.append(qid_rev)

            # FVGREV short — should survive
            tid_fvg, aid_fvg, qid_fvg = await _insert_trade_with_source(
                db_pool,
                source="FVGREV",
                direction="short",
                backtest_run_id=bt_run_id,
                opened_at=datetime(2026, 2, 10, 7, 35, tzinfo=PT),
            )
            trade_ids.append(tid_fvg)
            alert_ids.append(aid_fvg)
            qual_ids.append(qid_fvg)

            service = _make_service(db_pool, system_config)
            tc = TimeContext(
                ticker="MES",
                current_time=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            )

            pcs = _make_profile_config_service(settings)
            with patch(
                "services.trading.trade_service.get_profile_config_service",
                return_value=pcs,
            ):
                trade = await service._create_trade(
                    alert_id=uuid4(),
                    alert=_make_alert("REV", "bullish"),
                    time_context=tc,
                    backtest_run_id=str(bt_run_id),
                    account_name="Backtest",
                    ticker="MES",
                    position_config=POSITION_CONFIG,
                    exit_settings_config=EXIT_SETTINGS_CONFIG,
                )

            trade_ids.append(trade["id"])

            # REV short closed, FVGREV short preserved
            row_rev = await db_pool.fetchrow("SELECT status FROM trades WHERE id = $1", tid_rev)
            assert row_rev["status"] == "closed", "REV short should be closed"

            row_fvg = await db_pool.fetchrow("SELECT status FROM trades WHERE id = $1", tid_fvg)
            assert row_fvg["status"] == "open", "FVGREV short should survive REV direction change"

        finally:
            all_trades = await db_pool.fetch(
                "SELECT id FROM trades WHERE backtest_run_id = $1", bt_run_id
            )
            for t in all_trades:
                if t["id"] not in trade_ids:
                    trade_ids.append(t["id"])
            await _cleanup(db_pool, trade_ids, alert_ids, qual_ids, bt_run_id)


class TestCrossBoundaryDirectionChange:
    """Tests for direction change across backtest→SIM boundary.

    When a completed backtest leaves open long trades and a SIM short opens,
    the SIM trade should see and close the backtest's long trades via
    direction_change — because effective state includes both.
    """

    @pytest.mark.asyncio
    async def test_sim_trade_closes_backtest_long_via_direction_change(
        self, db_pool, system_config
    ):
        """SIM REV short closes backtest REV long (cross-boundary)."""
        bt_run_id = uuid4()
        trade_ids, alert_ids, qual_ids = [], [], []

        try:
            settings = _profile_settings(only_close_rev=True)
            await _insert_backtest_run(db_pool, bt_run_id, settings)

            # Mark the backtest run as completed so effective state includes it
            await db_pool.execute(
                """
                UPDATE backtest_runs
                SET status = 'completed',
                    completed_at = $2,
                    date_range_start = $3,
                    date_range_end = $3
                WHERE id = $1
                """,
                bt_run_id,
                datetime(2026, 2, 10, 13, 30, tzinfo=PT),
                datetime(2026, 2, 10).date(),
            )

            # Backtest left an open long REV trade
            tid_bt, aid_bt, qid_bt = await _insert_trade_with_source(
                db_pool,
                source="REV",
                direction="long",
                backtest_run_id=bt_run_id,
                opened_at=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            )
            trade_ids.append(tid_bt)
            alert_ids.append(aid_bt)
            qual_ids.append(qid_bt)

            # SIM trade opens short (no backtest_run_id)
            service = _make_service(db_pool, system_config)
            tc = TimeContext(
                ticker="MES",
                current_time=datetime(2026, 2, 10, 9, 0, tzinfo=PT),
            )

            pcs = _make_profile_config_service(settings)
            with patch(
                "services.trading.trade_service.get_profile_config_service",
                return_value=pcs,
            ):
                trade = await service._create_trade(
                    alert_id=uuid4(),
                    alert=_make_alert("REV", "bearish"),
                    time_context=tc,
                    backtest_run_id=None,  # SIM mode
                    account_name="SIM",
                    ticker="MES",
                    position_config=POSITION_CONFIG,
                    exit_settings_config=EXIT_SETTINGS_CONFIG,
                )

            trade_ids.append(trade["id"])

            # The backtest REV long should be closed by SIM direction change
            row = await db_pool.fetchrow("SELECT status FROM trades WHERE id = $1", tid_bt)
            assert row["status"] == "closed", (
                "Backtest REV long should be closed by SIM REV short direction change"
            )

        finally:
            all_trades = await db_pool.fetch(
                "SELECT id FROM trades WHERE backtest_run_id = $1 OR backtest_run_id IS NULL",
                bt_run_id,
            )
            extra_ids = [t["id"] for t in all_trades if t["id"] not in trade_ids]
            trade_ids.extend(extra_ids)
            await _cleanup(db_pool, trade_ids, alert_ids, qual_ids, bt_run_id)

    @pytest.mark.asyncio
    async def test_sim_trade_preserves_backtest_fvgrev_with_source_filter(
        self, db_pool, system_config
    ):
        """SIM REV short closes backtest REV long but preserves backtest FVGREV long."""
        bt_run_id = uuid4()
        trade_ids, alert_ids, qual_ids = [], [], []

        try:
            settings = _profile_settings(only_close_rev=True)
            await _insert_backtest_run(db_pool, bt_run_id, settings)

            await db_pool.execute(
                """
                UPDATE backtest_runs
                SET status = 'completed',
                    completed_at = $2,
                    date_range_start = $3,
                    date_range_end = $3
                WHERE id = $1
                """,
                bt_run_id,
                datetime(2026, 2, 10, 13, 30, tzinfo=PT),
                datetime(2026, 2, 10).date(),
            )

            # Backtest left an open long REV trade
            tid_rev, aid_rev, qid_rev = await _insert_trade_with_source(
                db_pool,
                source="REV",
                direction="long",
                backtest_run_id=bt_run_id,
                opened_at=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            )
            trade_ids.append(tid_rev)
            alert_ids.append(aid_rev)
            qual_ids.append(qid_rev)

            # Backtest also left an open long FVGREV trade
            tid_fvg, aid_fvg, qid_fvg = await _insert_trade_with_source(
                db_pool,
                source="FVGREV",
                direction="long",
                backtest_run_id=bt_run_id,
                opened_at=datetime(2026, 2, 10, 8, 5, tzinfo=PT),
            )
            trade_ids.append(tid_fvg)
            alert_ids.append(aid_fvg)
            qual_ids.append(qid_fvg)

            service = _make_service(db_pool, system_config)
            tc = TimeContext(
                ticker="MES",
                current_time=datetime(2026, 2, 10, 9, 0, tzinfo=PT),
            )

            pcs = _make_profile_config_service(settings)
            with patch(
                "services.trading.trade_service.get_profile_config_service",
                return_value=pcs,
            ):
                trade = await service._create_trade(
                    alert_id=uuid4(),
                    alert=_make_alert("REV", "bearish"),
                    time_context=tc,
                    backtest_run_id=None,
                    account_name="SIM",
                    ticker="MES",
                    position_config=POSITION_CONFIG,
                    exit_settings_config=EXIT_SETTINGS_CONFIG,
                )

            trade_ids.append(trade["id"])

            # REV long closed, FVGREV long preserved
            row_rev = await db_pool.fetchrow("SELECT status FROM trades WHERE id = $1", tid_rev)
            assert row_rev["status"] == "closed", "Backtest REV long should be closed"

            row_fvg = await db_pool.fetchrow("SELECT status FROM trades WHERE id = $1", tid_fvg)
            assert row_fvg["status"] == "open", (
                "Backtest FVGREV long should survive REV direction change"
            )

        finally:
            all_trades = await db_pool.fetch(
                "SELECT id FROM trades WHERE backtest_run_id = $1 OR backtest_run_id IS NULL",
                bt_run_id,
            )
            extra_ids = [t["id"] for t in all_trades if t["id"] not in trade_ids]
            trade_ids.extend(extra_ids)
            await _cleanup(db_pool, trade_ids, alert_ids, qual_ids, bt_run_id)
