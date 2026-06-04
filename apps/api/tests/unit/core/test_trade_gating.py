"""
Unit tests for trade gating stages (8-12) in the qualification pipeline.

Tests cover:
- Stage 8: Market hours check
- Stage 8b: Allowed trading windows check
- Stage 10: Max open trades check
- Stage 11: MAC price movement check
- Stage 12: Last entry time (RTH only) check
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
        "open_contracts": 0,
        "max_open_contracts": 3,
        "position_quantity": 3,
        "last_entry_time_during_rth": None,
        "system_timezone": TIMEZONE_PT,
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

        result = qualifier.process(alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time)

        assert result.action == "trade"

    def test_all_gates_pass_returns_trade(self, qualifier):
        """When all gates pass, result is still trade."""
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        ctx = _make_gating_context()

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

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

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=saturday, gating_context=ctx
        )

        assert result.action == "skip"
        assert result.skip_reason == "outside_market_hours"

    def test_during_market_hours_passes(self, qualifier):
        """Alert during market hours should pass."""
        pt_tz = PT_TZ
        # Tuesday 8 AM PT — stocks open (6:30 AM - 1 PM PT)
        tuesday = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "SPX", "source": "REV"}
        ctx = _make_gating_context(current_time=tuesday)

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=tuesday, gating_context=ctx
        )

        assert result.action == "trade"

    def test_futures_default_rth_blocked_outside(self, qualifier):
        """Futures default: blocked outside RTH (3 AM PT)."""
        pt_tz = PT_TZ
        # Tuesday 3 AM PT — outside RTH
        early_morning = pt_tz.localize(datetime(2026, 1, 6, 3, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(current_time=early_morning)

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=early_morning, gating_context=ctx
        )

        assert result.action == "skip"

    def test_futures_extended_hours_afternoon_passes(self, qualifier):
        """Futures post-maintenance (3 PM PT) should pass with allow_extended_hours."""
        pt_tz = PT_TZ
        afternoon = pt_tz.localize(datetime(2026, 1, 6, 15, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(
            current_time=afternoon, allow_opening_trades_during_extended_hours=True
        )

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=afternoon, gating_context=ctx
        )

        assert result.action == "trade"

    def test_futures_extended_hours_overnight_passes(self, qualifier):
        """Futures at 6:09 AM PT (overnight Globex) should pass with allow_extended_hours."""
        pt_tz = PT_TZ
        # Tuesday 6:09 AM PT — before RTH open but Globex has been running since 3 PM PT prev day
        early = pt_tz.localize(datetime(2026, 1, 6, 6, 9))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(
            current_time=early, allow_opening_trades_during_extended_hours=True
        )

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=early, gating_context=ctx
        )

        assert result.action == "trade"

    def test_futures_extended_hours_pre_dawn_passes(self, qualifier):
        """Futures at 3 AM PT (overnight Globex) should pass with allow_extended_hours."""
        pt_tz = PT_TZ
        pre_dawn = pt_tz.localize(datetime(2026, 1, 7, 3, 0))  # Wednesday 3 AM PT
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(
            current_time=pre_dawn, allow_opening_trades_during_extended_hours=True
        )

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=pre_dawn, gating_context=ctx
        )

        assert result.action == "trade"

    def test_futures_extended_hours_maintenance_blocked(self, qualifier):
        """Futures during CME maintenance (2:15-3:00 PM PT) should be blocked."""
        pt_tz = PT_TZ
        maintenance = pt_tz.localize(datetime(2026, 1, 6, 14, 30))  # Tuesday 2:30 PM PT
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(
            current_time=maintenance, allow_opening_trades_during_extended_hours=True
        )

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=maintenance, gating_context=ctx
        )

        assert result.action == "skip"
        assert result.skip_reason == "outside_market_hours"

    def test_futures_extended_hours_saturday_blocked(self, qualifier):
        """Futures on Saturday should be blocked even with extended hours."""
        pt_tz = PT_TZ
        saturday = pt_tz.localize(datetime(2026, 1, 3, 10, 0))  # Saturday
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(
            current_time=saturday, allow_opening_trades_during_extended_hours=True
        )

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=saturday, gating_context=ctx
        )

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

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=early, gating_context=ctx
        )

        assert result.action == "skip"
        assert result.skip_reason == "outside_market_hours"

    def test_market_hours_in_trace(self, qualifier):
        """Market hours check should appear in qualification trace with correct effect."""
        pt_tz = PT_TZ
        tuesday = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(current_time=tuesday)

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=tuesday, gating_context=ctx
        )

        assert result.qualification_trace is not None
        steps_by_check = {s["check"]: s for s in result.qualification_trace["steps"]}
        assert steps_by_check["Market Hours"]["effect"] == "Open for MES"


class TestStage8aExtendedHoursStart:
    """Stage 8a: Extended-hours start window — gates 13:00-15:00 PT entries
    when ext-hours opening is on AND the user picked 'post_1500'.

    The default 'post_1300' preserves prior behavior (no extra blocking).
    'post_1500' is opt-in: skip the pre-ON window, allow only the ON session.
    """

    def test_post_1500_blocks_pre_on_window(self, qualifier):
        """post_1500: alert at 13:30 PT (pre-ON window) is blocked."""
        pt_tz = PT_TZ
        pre_on = pt_tz.localize(datetime(2026, 1, 6, 13, 30))  # Tuesday 1:30 PM PT
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(
            current_time=pre_on,
            allow_opening_trades_during_extended_hours=True,
            extended_hours_start="post_1500",
        )

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=pre_on, gating_context=ctx
        )

        assert result.action == "skip"
        assert result.skip_reason == "extended_hours_pre_on_skipped"

    def test_post_1500_allows_on_session(self, qualifier):
        """post_1500: alert at 15:30 PT (ON session) passes."""
        pt_tz = PT_TZ
        on_session = pt_tz.localize(datetime(2026, 1, 6, 15, 30))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(
            current_time=on_session,
            allow_opening_trades_during_extended_hours=True,
            extended_hours_start="post_1500",
        )

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=on_session, gating_context=ctx
        )

        assert result.action == "trade"

    def test_post_1500_allows_rth(self, qualifier):
        """post_1500 only gates the pre-ON window; RTH (e.g., 8 AM PT) is unaffected."""
        pt_tz = PT_TZ
        rth = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(
            current_time=rth,
            allow_opening_trades_during_extended_hours=True,
            extended_hours_start="post_1500",
        )

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=rth, gating_context=ctx
        )

        assert result.action == "trade"

    def test_post_1300_default_allows_pre_on_window(self, qualifier):
        """post_1300 (default): alert at 13:30 PT passes — current behavior preserved."""
        pt_tz = PT_TZ
        pre_on = pt_tz.localize(datetime(2026, 1, 6, 13, 30))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(
            current_time=pre_on,
            allow_opening_trades_during_extended_hours=True,
            # extended_hours_start defaults to "post_1300"
        )

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=pre_on, gating_context=ctx
        )

        assert result.action == "trade"

    def test_ext_hours_disabled_means_no_post_1500_gating(self, qualifier):
        """post_1500 has no effect when ext-hours opening is off — RTH-only mode
        already blocks 13:30 PT via Stage 8 (Market Hours).
        """
        pt_tz = PT_TZ
        pre_on = pt_tz.localize(datetime(2026, 1, 6, 13, 30))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(
            current_time=pre_on,
            allow_opening_trades_during_extended_hours=False,
            extended_hours_start="post_1500",
        )

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=pre_on, gating_context=ctx
        )

        assert result.action == "skip"
        # Stage 8 (Market Hours) blocks first; never reaches Stage 8a
        assert result.skip_reason == "outside_market_hours"


class TestStage8bAllowedWindows:
    """Stage 8b: Allowed trading windows check."""

    def test_in_window_passes(self, qualifier):
        """Alert inside an allowed window should pass."""
        pt_tz = PT_TZ
        # 8:00 AM PT, window is 06:30-09:00
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(
            current_time=alert_time,
            allowed_windows=[(390, 540)],  # 06:30-09:00 in minutes
        )

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "trade"

    def test_outside_window_passes_qualifier(self, qualifier):
        """Qualifier no longer checks windows — subscriber handles that.

        Alerts outside windows still pass the qualifier; the subscriber
        routes them as exit_only or disqualified before reaching here.
        """
        pt_tz = PT_TZ
        # 10:00 AM PT, window is 06:30-09:00
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 10, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(
            current_time=alert_time,
            allowed_windows=[(390, 540)],  # 06:30-09:00 in minutes
        )

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        # Window enforcement moved to subscriber — qualifier passes through
        assert result.action == "trade"

    def test_empty_windows_allows_all(self, qualifier):
        """Empty allowed_windows list should allow all times (no restrictions)."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 10, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(
            current_time=alert_time,
            allowed_windows=[],
        )

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "trade"

    def test_multiple_windows_any_match(self, qualifier):
        """Alert in any of multiple windows should pass."""
        pt_tz = PT_TZ
        # 11:30 AM PT — in second window
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 11, 30))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(
            current_time=alert_time,
            allowed_windows=[
                (390, 540),  # 06:30-09:00
                (660, 720),  # 11:00-12:00
            ],
        )

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "trade"

    def test_at_window_boundary_start(self, qualifier):
        """Alert at exact window start should pass (inclusive)."""
        pt_tz = PT_TZ
        # 06:30 AM PT exactly
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 6, 30))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(
            current_time=alert_time,
            allowed_windows=[(390, 540)],  # 06:30-09:00
        )

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "trade"

    def test_at_window_boundary_end(self, qualifier):
        """Alert at exact window end should pass (inclusive)."""
        pt_tz = PT_TZ
        # 09:00 AM PT exactly
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 9, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(
            current_time=alert_time,
            allowed_windows=[(390, 540)],  # 06:30-09:00
        )

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "trade"

    def test_overnight_window_late_evening(self, qualifier):
        """Overnight window (15:00→06:30): 21:10 PM should pass."""
        pt_tz = PT_TZ
        # 9:10 PM PT, window is 15:00-06:30 (overnight)
        alert_time = pt_tz.localize(datetime(2026, 2, 2, 21, 10))
        alert = {"direction": "bearish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(
            current_time=alert_time,
            allow_opening_trades_during_extended_hours=True,
            allowed_windows=[(900, 390)],  # 15:00-06:30 (wraps past midnight)
        )

        result = qualifier.process(
            alert, {}, 7000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "trade"

    def test_overnight_window_early_morning(self, qualifier):
        """Overnight window (15:00→06:30): 03:00 AM should pass."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 2, 3, 3, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(
            current_time=alert_time,
            allow_opening_trades_during_extended_hours=True,
            allowed_windows=[(900, 390)],  # 15:00-06:30
        )

        result = qualifier.process(
            alert, {}, 7000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "trade"

    def test_overnight_window_at_start_boundary(self, qualifier):
        """Overnight window (15:00→06:30): exactly 15:00 should pass."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 2, 2, 15, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(
            current_time=alert_time,
            allow_opening_trades_during_extended_hours=True,
            allowed_windows=[(900, 390)],  # 15:00-06:30
        )

        result = qualifier.process(
            alert, {}, 7000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "trade"

    def test_overnight_window_at_end_boundary(self, qualifier):
        """Overnight window (15:00→06:30): exactly 06:30 should pass."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 2, 3, 6, 30))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(
            current_time=alert_time,
            allowed_windows=[(900, 390)],  # 15:00-06:30
        )

        result = qualifier.process(
            alert, {}, 7000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "trade"

    def test_overnight_window_outside_midday_passes_qualifier(self, qualifier):
        """Qualifier no longer checks windows — subscriber handles that."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 2, 3, 10, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(
            current_time=alert_time,
            allowed_windows=[(900, 390)],  # 15:00-06:30
        )

        result = qualifier.process(
            alert, {}, 7000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        # Window enforcement moved to subscriber — qualifier passes through
        assert result.action == "trade"

    def test_overnight_window_midnight(self, qualifier):
        """Overnight window (15:00→06:30): midnight should pass."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 2, 3, 0, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(
            current_time=alert_time,
            allow_opening_trades_during_extended_hours=True,
            allowed_windows=[(900, 390)],  # 15:00-06:30
        )

        result = qualifier.process(
            alert, {}, 7000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "trade"


class TestStage10MaxOpenTrades:
    """Stage 10: Max open trades check."""

    def test_max_trades_reached_skips(self, qualifier):
        """Alert when max trades reached should be skipped."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(open_contracts=3, max_open_contracts=3)

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "skip"
        assert result.skip_reason == "max_contracts_reached"

    def test_below_max_trades_passes(self, qualifier):
        """Alert when below max trades should pass."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(open_contracts=2, max_open_contracts=3)

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "trade"

    def test_zero_open_trades_passes(self, qualifier):
        """Alert with no open trades should pass."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(open_contracts=0, max_open_contracts=3)

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "trade"

    def test_all_opposing_trades_allows(self, qualifier):
        """Short alert with 3 longs open (max=3) should pass — all are opposing."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bearish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(open_contracts=3, max_open_contracts=3, opposing_contracts=3)

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "trade"

    def test_same_direction_at_max_blocks(self, qualifier):
        """Long alert with 3 longs open (max=3) should block — no opposing trades."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(open_contracts=3, max_open_contracts=3, opposing_contracts=0)

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "skip"
        assert result.skip_reason == "max_contracts_reached"

    def test_mixed_directions_below_max_allows(self, qualifier):
        """Long alert with 2 longs + 1 short (max=3) should pass — only 2 same-direction."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(open_contracts=3, max_open_contracts=3, opposing_contracts=1)

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "trade"

    def test_mixed_directions_same_at_max_blocks(self, qualifier):
        """Long alert with 3 longs + 1 short (max=3) should block — 3 same-direction."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(open_contracts=4, max_open_contracts=3, opposing_contracts=1)

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "skip"
        assert result.skip_reason == "max_contracts_reached"


class TestStage10AdjustedQuantity:
    """Stage 10: Contract-based gating with adjusted quantity."""

    def test_partial_room_adjusts_quantity(self, qualifier):
        """When 4 contracts open, max=6, qty=3 → adjusted_quantity=2."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(open_contracts=4, max_open_contracts=6, position_quantity=3)

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "trade"
        assert result.adjusted_quantity == 2

    def test_exactly_enough_room_no_adjustment(self, qualifier):
        """When available == position_quantity, no adjustment needed."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(open_contracts=3, max_open_contracts=6, position_quantity=3)

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "trade"
        assert result.adjusted_quantity is None

    def test_more_than_enough_room_no_adjustment(self, qualifier):
        """When available > position_quantity, no adjustment needed."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(open_contracts=0, max_open_contracts=6, position_quantity=3)

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "trade"
        assert result.adjusted_quantity is None

    def test_one_contract_room_adjusts_to_one(self, qualifier):
        """When only 1 contract available, adjusted_quantity=1."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(open_contracts=5, max_open_contracts=6, position_quantity=3)

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "trade"
        assert result.adjusted_quantity == 1

    def test_opposing_contracts_free_room(self, qualifier):
        """Opposing contracts free up room: 5 open, 2 opposing, max=6, qty=3."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(
            open_contracts=5,
            max_open_contracts=6,
            opposing_contracts=2,
            position_quantity=3,
        )

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        # same_dir = 5 - 2 = 3, available = 6 - 3 = 3, qty = 3 → full qty
        assert result.action == "trade"
        assert result.adjusted_quantity is None

    def test_opposing_partial_frees_partial_room(self, qualifier):
        """Opposing contracts partially free room: 5 open, 1 opposing, max=5, qty=3."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(
            open_contracts=5,
            max_open_contracts=5,
            opposing_contracts=1,
            position_quantity=3,
        )

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        # same_dir = 5 - 1 = 4, available = 5 - 4 = 1, qty = 3 → adjusted to 1
        assert result.action == "trade"
        assert result.adjusted_quantity == 1

    def test_trace_shows_reduced_qty(self, qualifier):
        """Qualification trace shows reduced quantity details."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(open_contracts=4, max_open_contracts=6, position_quantity=3)

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        trace = result.qualification_trace
        assert trace is not None
        steps = trace["steps"]
        max_step = next(s for s in steps if s["check"] == "Max Open Contracts")
        assert "reduced qty: 2/3" in max_step["effect"]

    def test_adjusted_quantity_in_to_dict(self, qualifier):
        """adjusted_quantity appears in to_dict() when set."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(open_contracts=4, max_open_contracts=6, position_quantity=3)

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        d = result.to_dict()
        assert d["adjusted_quantity"] == 2

    def test_adjusted_quantity_absent_in_to_dict_when_none(self, qualifier):
        """adjusted_quantity is NOT in to_dict() when not set."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(open_contracts=0, max_open_contracts=6, position_quantity=3)

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        d = result.to_dict()
        assert "adjusted_quantity" not in d


class TestOvernightMarginLimit:
    """Overnight margin counts SAME-DIRECTION contracts after accounting for the
    (closeable) opposing contracts a direction-change will free — identical logic
    to RTH; only the cap value and skip-reason label differ. A net-neutral
    reversal (close N opposing → open N) never exceeds the cap, so it's allowed
    overnight just as in RTH."""

    def test_overnight_full_opposing_reversal_allowed(self, qualifier):
        """Full book overnight but ALL opposing → a direction-change frees the room
        (close 6 → open up to 6, net never exceeds cap). Was wrongly blocked."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 21, 0))
        alert = {"direction": "bullish", "ticker": "MNQ", "source": "BBREV_CROSS"}
        ctx = _make_gating_context(
            current_time=alert_time,
            open_contracts=6,
            max_open_contracts=6,
            position_quantity=3,
            opposing_contracts=6,
            is_overnight=True,
            allow_opening_trades_during_extended_hours=True,
        )

        result = qualifier.process(
            alert, {}, 23800.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        # same_dir = 6 - 6 = 0, available = 6 - 0 = 6, qty 3 → full qty
        assert result.action == "trade"
        assert result.adjusted_quantity is None

    def test_overnight_same_direction_full_blocked(self, qualifier):
        """GUARD: full book overnight, NO opposing (all same-direction) → still
        blocked. The fix must not over-permit a genuine same-direction stack."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 21, 0))
        alert = {"direction": "bullish", "ticker": "MNQ", "source": "BBREV_CROSS"}
        ctx = _make_gating_context(
            current_time=alert_time,
            open_contracts=6,
            max_open_contracts=6,
            position_quantity=3,
            opposing_contracts=0,
            is_overnight=True,
            allow_opening_trades_during_extended_hours=True,
        )

        result = qualifier.process(
            alert, {}, 23800.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        # same_dir = 6 - 0 = 6, available = 6 - 6 = 0 → blocked
        assert result.action == "skip"
        assert result.skip_reason == "exceeds_overnight_margin_reqts"

    def test_overnight_total_within_limit_passes(self, qualifier):
        """3 contracts open + 3 new = 6 limit → passes at full qty."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 21, 0))
        alert = {"direction": "bullish", "ticker": "MNQ", "source": "BBREV_CROSS"}
        ctx = _make_gating_context(
            current_time=alert_time,
            open_contracts=3,
            max_open_contracts=6,
            position_quantity=3,
            opposing_contracts=3,
            is_overnight=True,
            allow_opening_trades_during_extended_hours=True,
        )

        result = qualifier.process(
            alert, {}, 23800.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "trade"
        assert result.adjusted_quantity is None

    def test_overnight_qty_reduced_to_fit(self, qualifier):
        """qty=4, max=3, open=0 → opens with 3."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 21, 0))
        alert = {"direction": "bullish", "ticker": "MNQ", "source": "BBREV_CROSS"}
        ctx = _make_gating_context(
            current_time=alert_time,
            open_contracts=0,
            max_open_contracts=3,
            position_quantity=4,
            opposing_contracts=0,
            is_overnight=True,
            allow_opening_trades_during_extended_hours=True,
        )

        result = qualifier.process(
            alert, {}, 23800.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "trade"
        assert result.adjusted_quantity == 3

    def test_overnight_qty_reduced_with_some_open(self, qualifier):
        """qty=4, max=3, open=1 → opens with 2."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 21, 0))
        alert = {"direction": "bullish", "ticker": "MNQ", "source": "BBREV_CROSS"}
        ctx = _make_gating_context(
            current_time=alert_time,
            open_contracts=1,
            max_open_contracts=3,
            position_quantity=4,
            opposing_contracts=0,
            is_overnight=True,
            allow_opening_trades_during_extended_hours=True,
        )

        result = qualifier.process(
            alert, {}, 23800.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "trade"
        assert result.adjusted_quantity == 2

    def test_overnight_opposing_freed_allows_reversal(self, qualifier):
        """Opposing contracts are FREED by the direction-change overnight too (not
        counted) — 3 open all opposing, max=3 → a reversal opens 3 (net stays 3)."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 21, 0))
        alert = {"direction": "bullish", "ticker": "MNQ", "source": "BBREV_CROSS"}
        ctx = _make_gating_context(
            current_time=alert_time,
            open_contracts=3,
            max_open_contracts=3,
            position_quantity=3,
            opposing_contracts=3,
            is_overnight=True,
            allow_opening_trades_during_extended_hours=True,
        )

        result = qualifier.process(
            alert, {}, 23800.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        # same_dir = 3 - 3 = 0, available = 3 - 0 = 3, qty 3 → full qty
        assert result.action == "trade"
        assert result.adjusted_quantity is None

    def test_overnight_partial_opposing_reduces_qty(self, qualifier):
        """Overnight with MIXED book: 2 opposing (freed) + 1 same-direction, max=3,
        qty=3 → same_dir=1, available=2 → qty trimmed to 2 (net 1 same + 2 new = 3)."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 21, 0))
        alert = {"direction": "bullish", "ticker": "MNQ", "source": "BBREV_CROSS"}
        ctx = _make_gating_context(
            current_time=alert_time,
            open_contracts=3,
            max_open_contracts=3,
            position_quantity=3,
            opposing_contracts=2,
            is_overnight=True,
            allow_opening_trades_during_extended_hours=True,
        )

        result = qualifier.process(
            alert, {}, 23800.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "trade"
        assert result.adjusted_quantity == 2

    def test_rth_same_dir_check_still_applies(self, qualifier):
        """During RTH (is_overnight=False), same-direction check applies as before."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bearish", "ticker": "MES", "source": "REV"}
        # 3 contracts open (all opposing to bearish), max=3 → same_dir=0, should pass
        ctx = _make_gating_context(
            open_contracts=3,
            max_open_contracts=3,
            opposing_contracts=3,
            is_overnight=False,
        )

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "trade"


class TestStage12LastEntryTime:
    """Stage 12: Last entry time (RTH only) check."""

    def test_past_last_entry_time_during_rth_skips(self, qualifier):
        """Alert past last entry time during RTH should be skipped."""
        pt_tz = PT_TZ
        # 12:55 PT, last entry at 12:50 — within RTH (6:30-13:00 PT for MES)
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 12, 55))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(current_time=alert_time, last_entry_time_during_rth="12:50")

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "skip"
        assert result.skip_reason == "past_last_entry_time_during_rth"

    def test_before_last_entry_time_passes(self, qualifier):
        """Alert before last entry time should pass."""
        pt_tz = PT_TZ
        # 12:30 PT, last entry at 12:50
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 12, 30))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(current_time=alert_time, last_entry_time_during_rth="12:50")

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "trade"

    def test_no_last_entry_time_passes(self, qualifier):
        """No last entry time configured should pass."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 12, 55))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(current_time=alert_time, last_entry_time_during_rth=None)

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "trade"

    def test_at_exactly_last_entry_time_skips(self, qualifier):
        """Alert at exactly last entry time during RTH should be skipped."""
        pt_tz = PT_TZ
        # Exactly 12:50 PT
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 12, 50))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(current_time=alert_time, last_entry_time_during_rth="12:50")

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.action == "skip"
        assert result.skip_reason == "past_last_entry_time_during_rth"

    def test_past_last_entry_time_during_extended_hours_not_blocked(self, qualifier):
        """Alert past last_entry_time during extended hours should NOT be blocked (RTH-only gate)."""
        pt_tz = PT_TZ
        # 3:30 PM PT — extended hours, past last_entry_time of 12:50
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 15, 30))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(
            current_time=alert_time,
            last_entry_time_during_rth="12:50",
            allow_opening_trades_during_extended_hours=True,
        )

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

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
            open_contracts=5,
            max_open_contracts=3,
        )

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=saturday, gating_context=ctx
        )

        # Should fail on market hours first
        assert result.skip_reason == "outside_market_hours"

    def test_skip_takes_priority_over_later_stages(self, qualifier):
        """Skip actions (Stages 8-11) should take priority over later stages (12)."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        # Max trades reached AND last_entry_time_during_rth set
        ctx = _make_gating_context(
            open_contracts=3,
            max_open_contracts=3,
            last_entry_time_during_rth="12:50",
        )

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        # Should fail on max trades (skip), not last_entry_time
        assert result.action == "skip"
        assert result.skip_reason == "max_contracts_reached"


class TestGatingTraceOutput:
    """Gating stages should produce useful trace output."""

    def test_all_gates_produce_trace_steps(self, qualifier):
        """When all gates pass, each stage should add a trace step with correct effect."""
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context()

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.qualification_trace is not None
        steps_by_check = {s["check"]: s for s in result.qualification_trace["steps"]}
        assert steps_by_check["Market Hours"]["effect"] == "Open for MES"
        assert (
            steps_by_check["Max Open Contracts"]["effect"]
            == "Pass (0/3 same-direction contracts, 0 opposing)"
        )
        assert steps_by_check["Last Entry Time (RTH)"]["effect"] == "N/A (not configured)"

    def test_blocked_gate_shows_blocker_in_trace(self, qualifier):
        """When a gate blocks, the trace should show BLOCKED."""
        pt_tz = PT_TZ
        saturday = pt_tz.localize(datetime(2026, 1, 10, 12, 0))
        alert = {"direction": "bullish", "ticker": "SPX", "source": "REV"}
        ctx = _make_gating_context(current_time=saturday)

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=saturday, gating_context=ctx
        )

        assert result.qualification_trace is not None
        market_hours_step = next(
            s for s in result.qualification_trace["steps"] if s["check"] == "Market Hours"
        )
        assert market_hours_step["effect"] == "BLOCKED: Outside market hours for SPX"

    def test_last_entry_time_skip_shows_in_trace(self, qualifier):
        """Last entry time skip should show in trace result."""
        pt_tz = PT_TZ
        # 12:55 PT, last entry at 12:50 — within RTH
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 12, 55))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}
        ctx = _make_gating_context(current_time=alert_time, last_entry_time_during_rth="12:50")

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time, gating_context=ctx
        )

        assert result.qualification_trace is not None
        assert result.qualification_trace["result"]["action"] == "disqualified"


class TestAdjustedQuantityInitialValue:
    """Kill mutant: `adjusted_quantity: Optional[int] = None` → `= ''` in process()."""

    def test_no_gating_context_adjusted_quantity_is_none(self, qualifier):
        """When no gating context, adjusted_quantity must be None (not empty string).

        With `= ""`, the result would have a truthy non-None adjusted_quantity,
        which downstream code (trade creation) would incorrectly treat as a
        quantity override.
        """
        pt_tz = PT_TZ
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        alert = {"direction": "bullish", "ticker": "MES", "source": "REV"}

        result = qualifier.process(alert, {}, 6000.0, level_ticker="MES", alert_time=alert_time)

        assert result.action == "trade"
        assert result.adjusted_quantity is None
