"""
Integration tests for trade-critical functions across contract rollover boundaries.

These tests verify that prices, SMA computation, exit decisions, and backtester
data loading all produce correct results when data spans a rollover (e.g.,
MNQH26 → MNQM6 with +214.50 offset on March 16, 2026).

Uses real PostgreSQL (testcontainers). No mocks for any price or trade logic.
"""

from datetime import date, datetime, time, timedelta
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
import pytz

from services.price_fetch_service import (
    PriceFetchService,
    init_price_fetch_service,
)

UTC = pytz.UTC
PT = pytz.timezone("US/Pacific")

# Realistic MNQ roll: H26→M6 on March 16, expires March 20, offset +214.50
ROLL_H26_M6 = {
    "ticker": "MNQ",
    "roll_date": date(2026, 3, 16),
    "expiration_date": date(2026, 3, 20),
    "expiry_month": "H",
    "expiry_year": 26,
    "offset_points": 214.50,
}


# =============================================================================
# Helpers
# =============================================================================


async def _clean(db) -> None:
    """Remove pre-populated data so tests control everything."""
    await db.execute("DELETE FROM contract_rollovers")
    await db.execute("DELETE FROM prices")
    await db.execute("DELETE FROM daily_closes")


async def _insert_roll(db, roll: dict) -> None:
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


async def _insert_prices_for_day(
    db,
    ticker: str,
    trading_date: date,
    base_price: float,
    contract_ticker: str,
    count: int = 200,
    interval_seconds: int = 5,
    drift_per_tick: float = 0.0,
) -> None:
    """Insert realistic price ticks for a trading day.

    Generates `count` prices starting at 06:30 PT (RTH open), spaced by
    `interval_seconds`, starting at `base_price` and drifting linearly.
    """
    start = PT.localize(datetime.combine(trading_date, time(6, 30))).astimezone(UTC)

    records = []
    for i in range(count):
        ts = start + timedelta(seconds=i * interval_seconds)
        price = base_price + (drift_per_tick * i)
        records.append((ticker, round(price, 2), "DATABENTO", ts, contract_ticker))

    await db.executemany(
        """
        INSERT INTO prices (ticker, price, source, created_at, contract_ticker)
        VALUES ($1, $2, $3, $4, $5)
        """,
        records,
    )


@pytest.fixture(autouse=True)
async def _clean_state(db):
    """Clean DB and caches before every test."""
    from context.time import invalidate_roll_offset_cache

    await _clean(db)
    # Clears both the price_fetch_service map cache and time.py's separate
    # _roll_offset_cache — without the latter, a prior test's roll schedule
    # leaks into the next (the two caches are independent module globals).
    invalidate_roll_offset_cache()
    yield


def _make_pfs(db) -> PriceFetchService:
    """Create PriceFetchService backed by test DB connection."""
    return PriceFetchService(get_db_pool=lambda: db)


# =============================================================================
# Test 1: BBREV SMA Exit Across Rollover Boundary
# =============================================================================


class TestSMAExitAcrossRoll:
    """Verify that the 1m 200 SMA exit correctly handles prices spanning a roll.

    Scenario: A BBREV long trade with SMA exit is open. The 1m SMA is computed
    from 7 days of prices. Days before the roll are on MNQH26 (contract price
    ~24000), days after are on MNQM6 (contract price ~24200). With correct
    adjustment (H26 + 214.50), all prices are in the continuous frame.
    """

    @pytest.mark.asyncio
    async def test_sma_computed_from_continuous_prices(self, db):
        """_get_sma_level in live mode uses PriceFetchService and returns
        a continuous-frame SMA, not a contract-frame SMA.

        Uses dates relative to today so the live-mode path (which uses
        datetime.now()) finds the prices within its 7-day warmup window.
        """
        from services.trading.trade_monitoring_service import TradeMonitoringService

        await _insert_roll(db, ROLL_H26_M6)

        today = datetime.now(PT).date()

        # Insert prices for recent days on different contracts.
        # Days 7-4 ago: H26 contract at 24000 (will get +214.50 offset)
        for days_ago in range(7, 3, -1):
            d = today - timedelta(days=days_ago)
            if d.weekday() >= 5:
                continue
            await _insert_prices_for_day(
                db, "MNQ", d, base_price=24000.00, contract_ticker="MNQH26", count=250
            )

        # Days 3-0 ago: M6 contract at 24214.50 (offset 0)
        for days_ago in range(3, -1, -1):
            d = today - timedelta(days=days_ago)
            if d.weekday() >= 5:
                continue
            await _insert_prices_for_day(
                db, "MNQ", d, base_price=24214.50, contract_ticker="MNQM6", count=250
            )

        init_price_fetch_service(get_db_pool=lambda: db)

        mock_config = MagicMock()
        mock_config.timezone = "US/Pacific"
        mock_config.market_close = "13:00"
        mock_config.daily_loss_limit = None

        svc = TradeMonitoringService(db_pool=db, system_config=mock_config)

        # 10-period SMA on 1-min candles needs ~10 minutes of data
        sma = await svc._get_sma_level("MNQ", "1m", 10, time_context=None)

        assert sma is not None
        # If prices are correctly adjusted, all values cluster around 24214.50
        # If NOT adjusted, pre-roll prices would be 24000 dragging the SMA down
        assert sma > 24200.0, (
            f"SMA {sma:.2f} is too low — H26 prices may not be offset-adjusted. "
            f"Expected ~24214 (continuous frame), got {sma:.2f} (likely contract frame)."
        )

    @pytest.mark.asyncio
    async def test_sma_exit_triggers_correctly_with_continuous_sma(self, db):
        """Full _check_sma_exit path: trade should NOT exit when price is
        near the correctly-computed continuous SMA, but WOULD exit if SMA were
        computed from wrong-frame prices."""
        from services.trading.trade_monitoring_service import TradeMonitoringService

        await _insert_roll(db, ROLL_H26_M6)

        today = datetime.now(PT).date()

        # Days 7-4 ago: H26 at 24000 (continuous = 24214.50)
        for days_ago in range(7, 3, -1):
            d = today - timedelta(days=days_ago)
            if d.weekday() >= 5:
                continue
            await _insert_prices_for_day(
                db, "MNQ", d, base_price=24000.00, contract_ticker="MNQH26", count=250
            )
        # Days 3-0: M6 at 24214.50
        for days_ago in range(3, -1, -1):
            d = today - timedelta(days=days_ago)
            if d.weekday() >= 5:
                continue
            await _insert_prices_for_day(
                db, "MNQ", d, base_price=24214.50, contract_ticker="MNQM6", count=250
            )

        init_price_fetch_service(get_db_pool=lambda: db)

        mock_config = MagicMock()
        mock_config.timezone = "US/Pacific"
        mock_config.market_close = "13:00"
        mock_config.daily_loss_limit = None

        svc = TradeMonitoringService(db_pool=db, system_config=mock_config)

        # Simulate a long BBREV trade at continuous-frame price, with SMA exit enabled
        trade = {
            "id": uuid4(),
            "ticker": "MNQ",
            "direction": "long",
            "alert_source": "BBREV_CROSS",
            "opened_at": datetime.now(PT) - timedelta(hours=1),
            "exit_settings": '{"sma_exit": {"enabled": true, "period": 10, "threshold_points": 5.0, "grace_minutes": 5}}',
        }

        # Current price slightly above the SMA (~24214.50)
        # With correct continuous SMA, trade should NOT exit
        result = await svc._check_sma_exit(
            trade=trade,
            current_price=24210.00,
            current_time=datetime.now(PT),
            time_context=None,
        )

        # SMA should be ~24214.50; current price 24210 is within 5pt threshold
        assert result is None, (
            "Trade should NOT exit — price is near continuous-frame SMA. "
            "If it exited, the SMA may have been computed from wrong-frame prices."
        )

    @pytest.mark.asyncio
    async def test_mac_exit_would_false_trigger_without_offset(self, db):
        """Demonstrate the bug this work fixes: without offset adjustment,
        the SMA is wrong and would cause incorrect exit decisions.

        This test verifies the SMA is NOT dragged down by unadjusted H26 prices.
        """
        from services.trading.trade_monitoring_service import TradeMonitoringService

        await _insert_roll(db, ROLL_H26_M6)

        today = datetime.now(PT).date()

        # 5 days ago through 2 days ago: H26 at 24000 (continuous = 24214.50)
        for days_ago in range(7, 1, -1):
            d = today - timedelta(days=days_ago)
            if d.weekday() >= 5:
                continue
            await _insert_prices_for_day(
                db, "MNQ", d, base_price=24000.00, contract_ticker="MNQH26", count=250
            )

        # Yesterday + today: M6 at 24214.50
        for days_ago in range(1, -1, -1):
            d = today - timedelta(days=days_ago)
            if d.weekday() >= 5:
                continue
            await _insert_prices_for_day(
                db, "MNQ", d, base_price=24214.50, contract_ticker="MNQM6", count=250
            )

        init_price_fetch_service(get_db_pool=lambda: db)

        mock_config = MagicMock()
        mock_config.timezone = "US/Pacific"
        mock_config.market_close = "13:00"
        mock_config.daily_loss_limit = None

        svc = TradeMonitoringService(db_pool=db, system_config=mock_config)

        sma = await svc._get_sma_level("MNQ", "1m", 10, time_context=None)

        # Without offset: SMA ≈ (24000 * many_days + 24214.50 * few) / total ≈ 24035
        # With offset: SMA ≈ 24214.50 (all days in same frame)
        # The difference is ~180 points — massive for trade decisions
        assert sma is not None
        assert sma > 24150.0, (
            f"SMA {sma:.2f} suggests H26 prices are NOT offset-adjusted. "
            f"Without offset: SMA ≈ 24035. With offset: SMA ≈ 24214."
        )


# =============================================================================
# Test 2: Backtester load_time_context Across Roll
# =============================================================================


class TestLoadTimeContextAcrossRoll:
    """Verify that load_time_context applies rollover offsets to prices.

    The backtester loads prices, warmup prices, and daily closes. All must
    be in the continuous frame to correctly compare against TV-sourced levels.
    """

    @pytest.mark.asyncio
    async def test_prices_offset_adjusted_in_time_context(self, db):
        """Prices loaded for a pre-roll date get the correct offset applied."""
        from context.time import load_time_context

        await _insert_roll(db, ROLL_H26_M6)

        # March 12 is pre-roll, prices are H26
        await _insert_prices_for_day(
            db,
            "MNQ",
            date(2026, 3, 12),
            base_price=24000.00,
            contract_ticker="MNQH26",
            count=100,
        )

        # Insert a minimal level so TimeContext isn't empty
        await db.execute(
            """
            INSERT INTO levels (ticker, name, display_name, price, source, created_at)
            VALUES ('MNQ', 'settlement', 'Settlement', 24200.00, 'KDL', $1)
            """,
            PT.localize(datetime(2026, 3, 12, 14, 0, 0)).astimezone(UTC),
        )

        ctx = await load_time_context(
            db_pool=db,
            backtest_date=date(2026, 3, 12),
            ticker="MNQ",
            tz=PT,
        )

        assert len(ctx.prices) > 0
        # All prices should be adjusted: 24000 + 214.50 = 24214.50
        for _ts, price in ctx.prices:
            assert price == pytest.approx(24214.50), (
                f"Price {price:.2f} should be 24214.50 (24000 + 214.50 offset)"
            )

    @pytest.mark.asyncio
    async def test_warmup_prices_offset_adjusted(self, db):
        """Warmup prices (prior 45 days) spanning a roll get correct offsets."""
        from context.time import load_time_context

        await _insert_roll(db, ROLL_H26_M6)

        # March 10 warmup day (H26)
        await _insert_prices_for_day(
            db,
            "MNQ",
            date(2026, 3, 10),
            base_price=23900.00,
            contract_ticker="MNQH26",
            count=50,
        )

        # March 18 is the backtest day (M6)
        await _insert_prices_for_day(
            db,
            "MNQ",
            date(2026, 3, 18),
            base_price=24300.00,
            contract_ticker="MNQM6",
            count=100,
        )

        ctx = await load_time_context(
            db_pool=db,
            backtest_date=date(2026, 3, 18),
            ticker="MNQ",
            tz=PT,
        )

        # Warmup should include March 10 prices, adjusted by +214.50
        if ctx.warmup_prices:
            warmup_set = {round(p, 2) for _, p in ctx.warmup_prices}
            assert 24114.50 in warmup_set or any(
                abs(p - 24114.50) < 1.0 for _, p in ctx.warmup_prices
            ), (
                f"Warmup prices should contain ~24114.50 (23900 + 214.50). "
                f"Got: {sorted(warmup_set)[:5]}"
            )

    @pytest.mark.asyncio
    async def test_daily_closes_offset_adjusted(self, db):
        """Daily closes spanning a roll get correct offsets for MA computation."""
        from context.time import load_time_context

        await _insert_roll(db, ROLL_H26_M6)

        # Insert daily closes: one pre-roll (H26), one post-roll (M6)
        await db.execute(
            """
            INSERT INTO daily_closes (ticker, trading_date, close_price) VALUES
                ('MNQ', '2026-03-12', 24000.00),
                ('MNQ', '2026-03-23', 24400.00)
            """
        )

        # Backtest on March 23 (post-roll)
        await _insert_prices_for_day(
            db,
            "MNQ",
            date(2026, 3, 23),
            base_price=24400.00,
            contract_ticker="MNQM6",
            count=50,
        )

        ctx = await load_time_context(
            db_pool=db,
            backtest_date=date(2026, 3, 23),
            ticker="MNQ",
            tz=PT,
        )

        if ctx.daily_closes:
            close_dict = {d: p for d, p in ctx.daily_closes}
            # March 12 close (pre-roll, H26 era): 24000 + 214.50 = 24214.50
            if date(2026, 3, 12) in close_dict:
                assert close_dict[date(2026, 3, 12)] == pytest.approx(24214.50), (
                    "March 12 daily close should be 24214.50 (24000 + 214.50)"
                )
            # March 23 close (post-roll, M6): 24400 + 0 = 24400
            if date(2026, 3, 23) in close_dict:
                assert close_dict[date(2026, 3, 23)] == pytest.approx(24400.00)

    @pytest.mark.asyncio
    async def test_prior_single_digit_contract_offset_applied(self, db):
        """A prior contract stored with IBKR's 1-digit localSymbol (MNQM6) must
        still get its offset in the backtester's TimeContext.

        Regression for the offset-map key-format bug: the schedule builds 2-digit
        keys (MNQM26) but live IBKR prices store 1-digit (MNQM6). When MNQM6 is the
        *current* contract (offset 0), a lookup miss is harmless — which is why the
        single-roll tests above never caught it. With a *later* roll (M6→U6) MNQM6
        becomes a prior contract needing +301.25; the missed lookup silently used
        the raw contract price ~301pt below the TV frame the alerts/levels live in.
        """
        from context.time import load_time_context

        await _insert_roll(db, ROLL_H26_M6)
        await _insert_roll(
            db,
            {
                "ticker": "MNQ",
                "roll_date": date(2026, 6, 15),
                "expiration_date": date(2026, 6, 18),
                "expiry_month": "M",
                "expiry_year": 26,
                "offset_points": 301.25,
            },
        )

        # May 19 sits between the two rolls — MNQM6 era, single-digit localSymbol.
        await _insert_prices_for_day(
            db,
            "MNQ",
            date(2026, 5, 19),
            base_price=29074.25,
            contract_ticker="MNQM6",
            count=100,
        )
        await db.execute(
            """
            INSERT INTO levels (ticker, name, display_name, price, source, created_at)
            VALUES ('MNQ', 'settlement', 'Settlement', 29375.00, 'KDL', $1)
            """,
            PT.localize(datetime(2026, 5, 19, 14, 0, 0)).astimezone(UTC),
        )

        ctx = await load_time_context(
            db_pool=db,
            backtest_date=date(2026, 5, 19),
            ticker="MNQ",
            tz=PT,
        )

        assert len(ctx.prices) > 0
        # MNQM6 is now a prior contract: 29074.25 + 301.25 = 29375.50 (TV frame).
        for _ts, price in ctx.prices:
            assert price == pytest.approx(29375.50), (
                f"Price {price:.2f} should be 29375.50 (29074.25 + 301.25 offset); "
                "a 0 offset means the single-digit contract_ticker missed the map."
            )


# =============================================================================
# Test 3: Trade Lifecycle Across Roll
# =============================================================================


class TestTradeLifecycleAcrossRoll:
    """Verify that a trade opened pre-roll and monitored post-roll uses
    correct continuous-frame prices throughout.

    This doesn't test the full TradeService (which needs too much infrastructure),
    but tests the price components that a trade depends on.
    """

    @pytest.mark.asyncio
    async def test_pre_roll_and_post_roll_prices_in_same_frame(self, db):
        """Prices from before and after the roll must be in the same frame
        so that P&L, stop loss, and TP calculations are consistent.

        A trade entered pre-roll at continuous price X should see post-roll
        prices in the same frame — the rollover should be invisible to trade logic.
        """
        await _insert_roll(db, ROLL_H26_M6)
        pfs = _make_pfs(db)

        # Entry day (March 12, H26): raw 24000, continuous 24214.50
        await _insert_prices_for_day(
            db,
            "MNQ",
            date(2026, 3, 12),
            base_price=24000.00,
            contract_ticker="MNQH26",
            count=50,
        )

        # Monitoring day (March 18, M6): raw 24250, continuous 24250
        await _insert_prices_for_day(
            db,
            "MNQ",
            date(2026, 3, 18),
            base_price=24250.00,
            contract_ticker="MNQM6",
            count=50,
        )

        entry_prices = await pfs.get_continuous_prices("MNQ", date(2026, 3, 12), "US/Pacific")
        monitor_prices = await pfs.get_continuous_prices("MNQ", date(2026, 3, 18), "US/Pacific")

        entry_price = entry_prices[0][1]
        monitor_price = monitor_prices[0][1]

        # Entry: 24000 + 214.50 = 24214.50
        assert entry_price == pytest.approx(24214.50)
        # Monitor: 24250 + 0 = 24250.00
        assert monitor_price == pytest.approx(24250.00)

        # P&L for a long trade: monitor - entry = 24250 - 24214.50 = +35.50 pts
        pnl_points = monitor_price - entry_price
        assert pnl_points == pytest.approx(35.50), (
            f"P&L should be +35.50 pts in continuous frame. Got {pnl_points:.2f}"
        )

    @pytest.mark.asyncio
    async def test_stop_loss_comparison_across_roll(self, db):
        """A stop loss set at entry time (continuous frame) should still
        be comparable to post-roll prices (also continuous frame)."""
        await _insert_roll(db, ROLL_H26_M6)
        pfs = _make_pfs(db)

        # Entry on H26 at continuous 24214.50
        await _insert_prices_for_day(
            db,
            "MNQ",
            date(2026, 3, 12),
            base_price=24000.00,
            contract_ticker="MNQH26",
            count=10,
        )

        entry_prices = await pfs.get_continuous_prices("MNQ", date(2026, 3, 12), "US/Pacific")
        entry_price = entry_prices[0][1]  # 24214.50

        # Stop loss: 50 points below entry = 24164.50
        stop_price = entry_price - 50.0
        assert stop_price == pytest.approx(24164.50)

        # Post-roll price at 24170 (continuous) — above stop, trade stays open
        await _insert_prices_for_day(
            db,
            "MNQ",
            date(2026, 3, 18),
            base_price=24170.00,
            contract_ticker="MNQM6",
            count=10,
        )
        post_prices = await pfs.get_continuous_prices("MNQ", date(2026, 3, 18), "US/Pacific")
        post_price = post_prices[0][1]  # 24170.00

        assert post_price > stop_price, (
            f"Post-roll price {post_price:.2f} should be above stop {stop_price:.2f}"
        )

        # Without offset adjustment on entry: entry would be 24000, stop would be 23950.
        # Post-roll price 24170 >> 23950, hiding a real -44.50 pt loss as a +220 pt gain.
        # The continuous frame prevents this error.

    @pytest.mark.asyncio
    async def test_key_level_comparison_across_roll(self, db):
        """A TV-sourced level (continuous frame) should be correctly comparable
        to offset-adjusted prices from any contract."""
        await _insert_roll(db, ROLL_H26_M6)
        pfs = _make_pfs(db)

        # TV KDL level at 24200 (always in continuous frame)
        tv_level_price = 24200.00

        # H26 price at raw 24000 (= continuous 24214.50)
        await _insert_prices_for_day(
            db,
            "MNQ",
            date(2026, 3, 12),
            base_price=24000.00,
            contract_ticker="MNQH26",
            count=10,
        )

        prices = await pfs.get_continuous_prices("MNQ", date(2026, 3, 12), "US/Pacific")
        continuous_price = prices[0][1]  # 24214.50

        # Distance from level: 24214.50 - 24200 = +14.50 pts (above level)
        distance = continuous_price - tv_level_price
        assert distance == pytest.approx(14.50)

        # Without offset: 24000 - 24200 = -200 pts (below level!)
        # This 214.50 pt error would cause completely wrong TP decisions.
        raw_distance = 24000.00 - tv_level_price
        assert raw_distance == pytest.approx(-200.00), "Sanity check: raw price IS below level"
