"""
Unit tests for trade gating stages (8-13) in the qualification pipeline.

Tests cover:
- Stage 8: Market hours check
- Stage 8b: Allowed trading windows check
- Stage 9: Allowed tickers check
- Stage 10: Max open trades check
- Stage 11: MAC price movement check
- Stage 12: Last entry time check
- Stage 13: Require approval check
"""

from datetime import datetime
from typing import Any

import pytest

pydantic = pytest.importorskip("pydantic", reason="pydantic required for trade gating tests")

from constants.market import PT_TZ, TIMEZONE_PT
from services.trading._qualification import (
    TradeAlertQualifier,
    TradeGatingContext,
)


@pytest.fixture
def base_config():
    """Minimal config for testing."""
    return {}


@pytest.fixture
def qualifier(base_config):
    """Create a qualifier instance with base config."""
    tz = PT_TZ
    return TradeAlertQualifier(base_config, tz)


def _make_gating_context(**overrides: Any) -> TradeGatingContext:
    """Helper to create a TradeGatingContext with sensible defaults."""
    pt_tz = PT_TZ
    defaults: dict[str, Any] = {
        "current_time": pt_tz.localize(datetime(2026, 1, 6, 8, 0)),  # Tuesday 8 AM PT
        "open_trade_count": 0,
        "max_open_trades": 3,
        "require_approval": False,
        "last_entry_time": None,
        "allowed_tickers": [],
        "system_timezone": TIMEZONE_PT,
        "current_market_price": None,
    }
    defaults.update(overrides)
    return TradeGatingContext(**defaults)


class TestGatingContextPassthrough:
    """When no gating_context is passed, gating stages are skipped entirely."""

    def test_no_gating_context_returns_trade(self, qualifier):
        """Without gating context, qualifier returns trade as before."""
        alert = {"direction": "bullish"}
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time)

        assert result.action == "trade"

    def test_all_gates_pass_returns_trade(self, qualifier):
        """When all gates pass, result is still trade."""
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        ctx = _make_gating_context()

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "trade"


class TestStage8MarketHours:
    """Stage 8: Market hours check."""

    def test_outside_market_hours_skips(self, qualifier):
        """Alert outside market hours should be skipped."""
        pt_tz = PT_TZ
        # Saturday at noon — market closed for all tickers
        saturday = pt_tz.localize(datetime(2026, 1, 10, 12, 0))
        alert = {"direction": "bullish", "ticker": "SPX", "source": "REV"}
        ctx = _make_gating_context(current_time=saturday)

        result = qualifier.process(alert, {}, 6000.0, alert_time=saturday, gating_context=ctx)

        assert result.action == "skip"
        assert result.skip_reason == "outside_market_hours"

    def test_during_market_hours_passes(self, qualifier):
        """Alert during market hours should pass."""
        pt_tz = PT_TZ
        # Tuesday 8 AM PT — stocks open (6:30 AM - 1 PM PT)
        tuesday = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "SPX", "source": "REV"}
        ctx = _make_gating_context(current_time=tuesday)

        result = qualifier.process(alert, {}, 6000.0, alert_time=tuesday, gating_context=ctx)

        assert result.action == "trade"

    def test_futures_default_rth_blocked_outside(self, qualifier):
        """Futures default: blocked outside RTH (3 AM PT)."""
        pt_tz = PT_TZ
        # Tuesday 3 AM PT — outside RTH
        early_morning = pt_tz.localize(datetime(2026, 1, 6, 3, 0))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(current_time=early_morning)

        result = qualifier.process(alert, {}, 6000.0, alert_time=early_morning, gating_context=ctx)

        assert result.action == "skip"

    def test_futures_extended_hours_afternoon_passes(self, qualifier):
        """Futures post-maintenance (3 PM PT) should pass with allow_extended_hours."""
        pt_tz = PT_TZ
        afternoon = pt_tz.localize(datetime(2026, 1, 6, 15, 0))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(
            current_time=afternoon, allow_opening_trades_during_extended_hours=True
        )

        result = qualifier.process(alert, {}, 6000.0, alert_time=afternoon, gating_context=ctx)

        assert result.action == "trade"

    def test_futures_extended_hours_overnight_passes(self, qualifier):
        """Futures at 6:09 AM PT (overnight Globex) should pass with allow_extended_hours."""
        pt_tz = PT_TZ
        # Tuesday 6:09 AM PT — before RTH open but Globex has been running since 3 PM PT prev day
        early = pt_tz.localize(datetime(2026, 1, 6, 6, 9))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(
            current_time=early, allow_opening_trades_during_extended_hours=True
        )

        result = qualifier.process(alert, {}, 6000.0, alert_time=early, gating_context=ctx)

        assert result.action == "trade"

    def test_futures_extended_hours_pre_dawn_passes(self, qualifier):
        """Futures at 3 AM PT (overnight Globex) should pass with allow_extended_hours."""
        pt_tz = PT_TZ
        pre_dawn = pt_tz.localize(datetime(2026, 1, 7, 3, 0))  # Wednesday 3 AM PT
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(
            current_time=pre_dawn, allow_opening_trades_during_extended_hours=True
        )

        result = qualifier.process(alert, {}, 6000.0, alert_time=pre_dawn, gating_context=ctx)

        assert result.action == "trade"

    def test_futures_extended_hours_maintenance_blocked(self, qualifier):
        """Futures during CME maintenance (2:15-3:00 PM PT) should be blocked."""
        pt_tz = PT_TZ
        maintenance = pt_tz.localize(datetime(2026, 1, 6, 14, 30))  # Tuesday 2:30 PM PT
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(
            current_time=maintenance, allow_opening_trades_during_extended_hours=True
        )

        result = qualifier.process(alert, {}, 6000.0, alert_time=maintenance, gating_context=ctx)

        assert result.action == "skip"
        assert result.skip_reason == "outside_market_hours"

    def test_futures_extended_hours_saturday_blocked(self, qualifier):
        """Futures on Saturday should be blocked even with extended hours."""
        pt_tz = PT_TZ
        saturday = pt_tz.localize(datetime(2026, 1, 3, 10, 0))  # Saturday
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(
            current_time=saturday, allow_opening_trades_during_extended_hours=True
        )

        result = qualifier.process(alert, {}, 6000.0, alert_time=saturday, gating_context=ctx)

        assert result.action == "skip"
        assert result.skip_reason == "outside_market_hours"

    def test_stocks_extended_hours_overnight_still_blocked(self, qualifier):
        """Stocks at 6:09 AM PT should be blocked even with allow_extended_hours."""
        pt_tz = PT_TZ
        early = pt_tz.localize(datetime(2026, 1, 6, 6, 9))
        alert = {"direction": "bullish", "ticker": "SPX", "source": "REV"}
        ctx = _make_gating_context(
            current_time=early, allow_opening_trades_during_extended_hours=True
        )

        result = qualifier.process(alert, {}, 6000.0, alert_time=early, gating_context=ctx)

        assert result.action == "skip"
        assert result.skip_reason == "outside_market_hours"

    def test_market_hours_in_trace(self, qualifier):
        """Market hours check should appear in qualification trace with correct effect."""
        pt_tz = PT_TZ
        tuesday = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(current_time=tuesday)

        result = qualifier.process(alert, {}, 6000.0, alert_time=tuesday, gating_context=ctx)

        assert result.qualification_trace is not None
        steps_by_check = {s["check"]: s for s in result.qualification_trace["steps"]}
        assert steps_by_check["Market Hours"]["effect"] == "Open for MES1"


class TestStage8bAllowedWindows:
    """Stage 8b: Allowed trading windows check."""

    def test_in_window_passes(self, qualifier):
        """Alert inside an allowed window should pass."""
        pt_tz = PT_TZ
        # 8:00 AM PT, window is 06:30-09:00
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(
            current_time=alert_time,
            allowed_windows=[(390, 540)],  # 06:30-09:00 in minutes
        )

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "trade"

    def test_outside_window_skips(self, qualifier):
        """Alert outside all allowed windows should be skipped."""
        pt_tz = PT_TZ
        # 10:00 AM PT, window is 06:30-09:00
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 10, 0))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(
            current_time=alert_time,
            allowed_windows=[(390, 540)],  # 06:30-09:00 in minutes
        )

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "skip"
        assert result.skip_reason == "outside_allowed_window:10:00"

    def test_empty_windows_allows_all(self, qualifier):
        """Empty allowed_windows list should allow all times (no restrictions)."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 10, 0))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(
            current_time=alert_time,
            allowed_windows=[],
        )

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "trade"

    def test_multiple_windows_any_match(self, qualifier):
        """Alert in any of multiple windows should pass."""
        pt_tz = PT_TZ
        # 11:30 AM PT — in second window
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 11, 30))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(
            current_time=alert_time,
            allowed_windows=[
                (390, 540),  # 06:30-09:00
                (660, 720),  # 11:00-12:00
            ],
        )

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "trade"

    def test_at_window_boundary_start(self, qualifier):
        """Alert at exact window start should pass (inclusive)."""
        pt_tz = PT_TZ
        # 06:30 AM PT exactly
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 6, 30))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(
            current_time=alert_time,
            allowed_windows=[(390, 540)],  # 06:30-09:00
        )

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "trade"

    def test_at_window_boundary_end(self, qualifier):
        """Alert at exact window end should pass (inclusive)."""
        pt_tz = PT_TZ
        # 09:00 AM PT exactly
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 9, 0))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(
            current_time=alert_time,
            allowed_windows=[(390, 540)],  # 06:30-09:00
        )

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "trade"

    def test_overnight_window_late_evening(self, qualifier):
        """Overnight window (15:00→06:30): 21:10 PM should pass."""
        pt_tz = PT_TZ
        # 9:10 PM PT, window is 15:00-06:30 (overnight)
        alert_time = pt_tz.localize(datetime(2026, 2, 2, 21, 10))
        alert = {"direction": "bearish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(
            current_time=alert_time,
            allow_opening_trades_during_extended_hours=True,
            allowed_windows=[(900, 390)],  # 15:00-06:30 (wraps past midnight)
        )

        result = qualifier.process(alert, {}, 7000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "trade"

    def test_overnight_window_early_morning(self, qualifier):
        """Overnight window (15:00→06:30): 03:00 AM should pass."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 2, 3, 3, 0))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(
            current_time=alert_time,
            allow_opening_trades_during_extended_hours=True,
            allowed_windows=[(900, 390)],  # 15:00-06:30
        )

        result = qualifier.process(alert, {}, 7000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "trade"

    def test_overnight_window_at_start_boundary(self, qualifier):
        """Overnight window (15:00→06:30): exactly 15:00 should pass."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 2, 2, 15, 0))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(
            current_time=alert_time,
            allow_opening_trades_during_extended_hours=True,
            allowed_windows=[(900, 390)],  # 15:00-06:30
        )

        result = qualifier.process(alert, {}, 7000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "trade"

    def test_overnight_window_at_end_boundary(self, qualifier):
        """Overnight window (15:00→06:30): exactly 06:30 should pass."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 2, 3, 6, 30))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(
            current_time=alert_time,
            allowed_windows=[(900, 390)],  # 15:00-06:30
        )

        result = qualifier.process(alert, {}, 7000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "trade"

    def test_overnight_window_outside_midday(self, qualifier):
        """Overnight window (15:00→06:30): 10:00 AM should be blocked."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 2, 3, 10, 0))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(
            current_time=alert_time,
            allowed_windows=[(900, 390)],  # 15:00-06:30
        )

        result = qualifier.process(alert, {}, 7000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "skip"
        assert result.skip_reason == "outside_allowed_window:10:00"

    def test_overnight_window_midnight(self, qualifier):
        """Overnight window (15:00→06:30): midnight should pass."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 2, 3, 0, 0))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(
            current_time=alert_time,
            allow_opening_trades_during_extended_hours=True,
            allowed_windows=[(900, 390)],  # 15:00-06:30
        )

        result = qualifier.process(alert, {}, 7000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "trade"


class TestStage9AllowedTickers:
    """Stage 9: Allowed tickers check."""

    def test_ticker_not_in_allowed_list_skips(self, qualifier):
        """Alert for ticker not in allowed list should be skipped."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MNQ1", "source": "REV"}
        ctx = _make_gating_context(allowed_tickers=["MES1", "SPX"])

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "skip"
        assert result.skip_reason == "ticker_MNQ1_not_allowed"

    def test_ticker_in_allowed_list_passes(self, qualifier):
        """Alert for ticker in allowed list should pass."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(allowed_tickers=["MES1", "SPX"])

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "trade"

    def test_empty_allowed_list_allows_all(self, qualifier):
        """Empty allowed tickers list means all tickers are allowed."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MNQ1", "source": "REV"}
        ctx = _make_gating_context(allowed_tickers=[])

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "trade"


class TestStage10MaxOpenTrades:
    """Stage 10: Max open trades check."""

    def test_max_trades_reached_skips(self, qualifier):
        """Alert when max trades reached should be skipped."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(open_trade_count=3, max_open_trades=3)

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "skip"
        assert result.skip_reason == "max_trades_3_reached"

    def test_below_max_trades_passes(self, qualifier):
        """Alert when below max trades should pass."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(open_trade_count=2, max_open_trades=3)

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "trade"

    def test_zero_open_trades_passes(self, qualifier):
        """Alert with no open trades should pass."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(open_trade_count=0, max_open_trades=3)

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "trade"

    def test_all_opposing_trades_allows(self, qualifier):
        """Short alert with 3 longs open (max=3) should pass — all are opposing."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bearish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(open_trade_count=3, max_open_trades=3, opposing_trade_count=3)

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "trade"

    def test_same_direction_at_max_blocks(self, qualifier):
        """Long alert with 3 longs open (max=3) should block — no opposing trades."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(open_trade_count=3, max_open_trades=3, opposing_trade_count=0)

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "skip"
        assert result.skip_reason == "max_trades_3_reached"

    def test_mixed_directions_below_max_allows(self, qualifier):
        """Long alert with 2 longs + 1 short (max=3) should pass — only 2 same-direction."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(open_trade_count=3, max_open_trades=3, opposing_trade_count=1)

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "trade"

    def test_mixed_directions_same_at_max_blocks(self, qualifier):
        """Long alert with 3 longs + 1 short (max=3) should block — 3 same-direction."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(open_trade_count=4, max_open_trades=3, opposing_trade_count=1)

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "skip"
        assert result.skip_reason == "max_trades_3_reached"


class TestStage11MacPriceMovement:
    """Stage 11: MAC price movement check."""

    def test_bearish_mac_price_rose_skips(self, qualifier):
        """Bearish MAC with price moved up should be skipped."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {
            "direction": "bearish",
            "ticker": "MES1",
            "source": "MAC",
            "price": 6950.00,
        }
        ctx = _make_gating_context(current_market_price=6960.00)

        result = qualifier.process(alert, {}, 6950.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "skip"
        assert result.skip_reason == "mac_price_moved_up_bearish:6950.00->6960.00"

    def test_bearish_mac_price_dropped_passes(self, qualifier):
        """Bearish MAC with price moved down should pass."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {
            "direction": "bearish",
            "ticker": "MES1",
            "source": "MAC",
            "price": 6950.00,
        }
        ctx = _make_gating_context(current_market_price=6940.00)

        result = qualifier.process(alert, {}, 6950.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "trade"

    def test_bullish_mac_price_dropped_skips(self, qualifier):
        """Bullish MAC with price moved down should be skipped."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {
            "direction": "bullish",
            "ticker": "MES1",
            "source": "MAC",
            "price": 6950.00,
        }
        ctx = _make_gating_context(current_market_price=6940.00)

        result = qualifier.process(alert, {}, 6950.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "skip"
        assert result.skip_reason == "mac_price_moved_down_bullish:6950.00->6940.00"

    def test_bullish_mac_price_rose_passes(self, qualifier):
        """Bullish MAC with price moved up should pass."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {
            "direction": "bullish",
            "ticker": "MES1",
            "source": "MAC",
            "price": 6950.00,
        }
        ctx = _make_gating_context(current_market_price=6960.00)

        result = qualifier.process(alert, {}, 6950.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "trade"

    def test_non_mac_alert_not_affected(self, qualifier):
        """Non-MAC alerts should not be affected by MAC price check."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {
            "direction": "bearish",
            "ticker": "MES1",
            "source": "REV",
            "price": 6950.00,
        }
        # Price moved against direction — should still pass for REV
        ctx = _make_gating_context(current_market_price=6960.00)

        result = qualifier.process(alert, {}, 6950.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "trade"

    def test_mac_no_current_price_passes(self, qualifier):
        """MAC alert with no current price available should pass."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {
            "direction": "bearish",
            "ticker": "MES1",
            "source": "MAC",
            "price": 6950.00,
        }
        ctx = _make_gating_context(current_market_price=None)

        result = qualifier.process(alert, {}, 6950.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "trade"

    def test_bearish_mac_price_equal_skips(self, qualifier):
        """Bearish MAC with price equal to alert price should be skipped."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {
            "direction": "bearish",
            "ticker": "MES1",
            "source": "MAC",
            "price": 6950.00,
        }
        ctx = _make_gating_context(current_market_price=6950.00)

        result = qualifier.process(alert, {}, 6950.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "skip"
        assert result.skip_reason == "mac_price_moved_up_bearish:6950.00->6950.00"


class TestStage12LastEntryTime:
    """Stage 12: Last entry time check."""

    def test_past_last_entry_time_requires_confirmation(self, qualifier):
        """Alert past last entry time should require confirmation."""
        pt_tz = PT_TZ
        # 12:55 PT, last entry at 12:50
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 12, 55))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(current_time=alert_time, last_entry_time="12:50")

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "confirmation_required"
        assert result.skip_reason == "past_last_entry_time"

    def test_before_last_entry_time_passes(self, qualifier):
        """Alert before last entry time should pass."""
        pt_tz = PT_TZ
        # 12:30 PT, last entry at 12:50
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 12, 30))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(current_time=alert_time, last_entry_time="12:50")

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "trade"

    def test_no_last_entry_time_passes(self, qualifier):
        """No last entry time configured (backtest mode) should pass."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 12, 55))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(current_time=alert_time, last_entry_time=None)

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "trade"

    def test_at_exactly_last_entry_time_requires_confirmation(self, qualifier):
        """Alert at exactly last entry time should require confirmation."""
        pt_tz = PT_TZ
        # Exactly 12:50 PT
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 12, 50))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(current_time=alert_time, last_entry_time="12:50")

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "confirmation_required"
        assert result.skip_reason == "past_last_entry_time"


class TestStage13RequireApproval:
    """Stage 13: Require approval check."""

    def test_require_approval_enabled_requires_confirmation(self, qualifier):
        """When require_approval is True, trade should require confirmation."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(require_approval=True)

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "confirmation_required"
        assert result.skip_reason == "require_approval_enabled"

    def test_require_approval_disabled_passes(self, qualifier):
        """When require_approval is False, trade should pass."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(require_approval=False)

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time, gating_context=ctx)

        assert result.action == "trade"


class TestGatingOrder:
    """Gating stages are ordered cheapest/most-likely-to-reject first."""

    def test_market_hours_checked_before_max_trades(self, qualifier):
        """Market hours (Stage 8) should be checked before max trades (Stage 10)."""
        pt_tz = PT_TZ
        # Saturday — market closed
        saturday = pt_tz.localize(datetime(2026, 1, 10, 12, 0))
        alert = {"direction": "bullish", "ticker": "SPX", "source": "REV"}
        # Both market hours AND max trades would fail
        ctx = _make_gating_context(
            current_time=saturday,
            open_trade_count=5,
            max_open_trades=3,
        )

        result = qualifier.process(alert, {}, 6000.0, alert_time=saturday, gating_context=ctx)

        # Should fail on market hours first
        assert result.skip_reason == "outside_market_hours"

    def test_skip_takes_priority_over_confirmation(self, qualifier):
        """Skip actions (Stages 8-11) should take priority over confirmation (12-13)."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MNQ1", "source": "REV"}
        # Ticker not allowed AND require_approval=True
        ctx = _make_gating_context(
            allowed_tickers=["MES1"],
            require_approval=True,
        )

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time, gating_context=ctx)

        # Should fail on allowed tickers (skip), not require_approval (confirmation)
        assert result.action == "skip"
        assert result.skip_reason == "ticker_MNQ1_not_allowed"


class TestGatingTraceOutput:
    """Gating stages should produce useful trace output."""

    def test_all_gates_produce_trace_steps(self, qualifier):
        """When all gates pass, each stage should add a trace step with correct effect."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context()

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time, gating_context=ctx)

        assert result.qualification_trace is not None
        steps_by_check = {s["check"]: s for s in result.qualification_trace["steps"]}
        assert steps_by_check["Market Hours"]["effect"] == "Open for MES1"
        assert steps_by_check["Allowed Tickers"]["effect"] == "No restrictions"
        assert (
            steps_by_check["Max Open Trades"]["effect"] == "Pass (0/3 same-direction, 0 opposing)"
        )
        assert steps_by_check["Last Entry Time"]["effect"] == "N/A (not configured)"
        assert steps_by_check["Require Approval"]["effect"] == "Not required"

    def test_blocked_gate_shows_blocker_in_trace(self, qualifier):
        """When a gate blocks, the trace should show BLOCKED."""
        pt_tz = PT_TZ
        saturday = pt_tz.localize(datetime(2026, 1, 10, 12, 0))
        alert = {"direction": "bullish", "ticker": "SPX", "source": "REV"}
        ctx = _make_gating_context(current_time=saturday)

        result = qualifier.process(alert, {}, 6000.0, alert_time=saturday, gating_context=ctx)

        assert result.qualification_trace is not None
        market_hours_step = next(
            s for s in result.qualification_trace["steps"] if s["check"] == "Market Hours"
        )
        assert market_hours_step["effect"] == "BLOCKED: Outside market hours for SPX"

    def test_confirmation_required_shows_in_trace(self, qualifier):
        """Confirmation_required action should show in trace result."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES1", "source": "REV"}
        ctx = _make_gating_context(require_approval=True)

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time, gating_context=ctx)

        assert result.qualification_trace is not None
        assert result.qualification_trace["result"]["action"] == "confirmation_required"
