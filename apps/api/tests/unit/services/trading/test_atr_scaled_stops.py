"""
Tests for ATR-scaled stop loss resolution.

Verifies that when atr_scale is configured on stop_loss settings,
the stop distance adapts to session ATR instead of using fixed points.
"""

from datetime import datetime
from unittest.mock import MagicMock

import pytest

from constants.market import PT_TZ
from context import TimeContext
from schemas.trading_profiles import (
    AtrScaleConfig,
    ExitSettings,
    StopLossSettings,
    TighterStopSettings,
)

PT = PT_TZ


def _make_time_context_with_atr(session_atr_value: float | None) -> TimeContext:
    """Create a TimeContext mock that returns a fixed session ATR."""
    tc = MagicMock(spec=TimeContext)
    tc.current_time = datetime(2026, 3, 18, 10, 0, tzinfo=PT)
    tc.get_session_atr = MagicMock(return_value=session_atr_value)
    return tc


class TestAtrScaledStopResolution:
    """Tests for _resolve_exit_settings_from_config with ATR scaling."""

    def test_no_atr_scale_uses_fixed_stop(self):
        """Without atr_scale, stop uses fixed initial points (existing behavior)."""
        from services.trading.trade_service import TradeService

        svc = MagicMock(spec=TradeService)
        exit_settings = ExitSettings(stop_loss=StopLossSettings(initial=50.0))
        result = TradeService._resolve_exit_settings_from_config(svc, exit_settings, 6000.0, "long")
        assert result["stop_loss"]["price"] == pytest.approx(5950.0)

    def test_atr_scale_widens_stop_on_volatile_session(self):
        """ATR-scaled stop should be wider than fixed when session ATR is high."""
        from services.trading.trade_service import TradeService

        svc = MagicMock(spec=TradeService)
        tc = _make_time_context_with_atr(25.0)  # High session ATR
        exit_settings = ExitSettings(
            stop_loss=StopLossSettings(
                initial=50.0,
                atr_scale=AtrScaleConfig(factor=3.0, period=14),
            )
        )
        result = TradeService._resolve_exit_settings_from_config(
            svc, exit_settings, 6000.0, "long", tc
        )
        # factor=3.0 * ATR=25.0 = 75.0 pts > floor=50.0
        assert result["stop_loss"]["price"] == pytest.approx(5925.0)

    def test_atr_scale_respects_floor(self):
        """When ATR-scaled stop is smaller than floor, use floor."""
        from services.trading.trade_service import TradeService

        svc = MagicMock(spec=TradeService)
        tc = _make_time_context_with_atr(10.0)  # Low session ATR
        exit_settings = ExitSettings(
            stop_loss=StopLossSettings(
                initial=50.0,
                atr_scale=AtrScaleConfig(factor=3.0, period=14),
            )
        )
        result = TradeService._resolve_exit_settings_from_config(
            svc, exit_settings, 6000.0, "long", tc
        )
        # factor=3.0 * ATR=10.0 = 30.0 pts < floor=50.0 → use 50.0
        assert result["stop_loss"]["price"] == pytest.approx(5950.0)

    def test_atr_scale_custom_floor(self):
        """Custom floor overrides initial as the minimum."""
        from services.trading.trade_service import TradeService

        svc = MagicMock(spec=TradeService)
        tc = _make_time_context_with_atr(10.0)
        exit_settings = ExitSettings(
            stop_loss=StopLossSettings(
                initial=50.0,
                atr_scale=AtrScaleConfig(factor=3.0, period=14, floor=40.0),
            )
        )
        result = TradeService._resolve_exit_settings_from_config(
            svc, exit_settings, 6000.0, "long", tc
        )
        # factor=3.0 * ATR=10.0 = 30.0 < floor=40.0 → use 40.0
        assert result["stop_loss"]["price"] == pytest.approx(5960.0)

    def test_atr_scale_short_direction(self):
        """ATR-scaled stop works correctly for short trades."""
        from services.trading.trade_service import TradeService

        svc = MagicMock(spec=TradeService)
        tc = _make_time_context_with_atr(20.0)
        exit_settings = ExitSettings(
            stop_loss=StopLossSettings(
                initial=50.0,
                atr_scale=AtrScaleConfig(factor=3.0, period=14),
            )
        )
        result = TradeService._resolve_exit_settings_from_config(
            svc, exit_settings, 6000.0, "short", tc
        )
        # factor=3.0 * ATR=20.0 = 60.0 > floor=50.0 → stop at 6060
        assert result["stop_loss"]["price"] == pytest.approx(6060.0)

    def test_atr_scale_no_time_context_falls_back_to_fixed(self):
        """Without time_context (live mode), ATR scaling is skipped."""
        from services.trading.trade_service import TradeService

        svc = MagicMock(spec=TradeService)
        exit_settings = ExitSettings(
            stop_loss=StopLossSettings(
                initial=50.0,
                atr_scale=AtrScaleConfig(factor=3.0, period=14),
            )
        )
        # No time_context passed
        result = TradeService._resolve_exit_settings_from_config(svc, exit_settings, 6000.0, "long")
        # Falls back to fixed initial=50
        assert result["stop_loss"]["price"] == pytest.approx(5950.0)

    def test_atr_scale_none_atr_falls_back_to_fixed(self):
        """When session ATR returns None (insufficient data), use fixed stop."""
        from services.trading.trade_service import TradeService

        svc = MagicMock(spec=TradeService)
        tc = _make_time_context_with_atr(None)
        exit_settings = ExitSettings(
            stop_loss=StopLossSettings(
                initial=50.0,
                atr_scale=AtrScaleConfig(factor=3.0, period=14),
            )
        )
        result = TradeService._resolve_exit_settings_from_config(
            svc, exit_settings, 6000.0, "long", tc
        )
        assert result["stop_loss"]["price"] == pytest.approx(5950.0)


class TestAtrScaledTighterStop:
    """Tests for ATR-scaled tighter stop resolution."""

    def test_tighter_stop_atr_scaled(self):
        """Tighter stop should use ATR-scaled distance when configured."""
        from services.trading.trade_service import TradeService

        svc = MagicMock(spec=TradeService)
        tc = _make_time_context_with_atr(20.0)
        exit_settings = ExitSettings(
            stop_loss=StopLossSettings(
                initial=50.0,
                tighter=TighterStopSettings(
                    enabled=True,
                    stop_points=13.0,
                    trigger_points=35.0,
                    atr_scale=AtrScaleConfig(factor=1.0, period=14),
                ),
            )
        )
        result = TradeService._resolve_exit_settings_from_config(
            svc, exit_settings, 6000.0, "long", tc
        )
        tighter = result["stop_loss"]["tighter"]
        # factor=1.0 * ATR=20.0 = 20.0 > floor=13.0 → use 20.0, stored loss-side (-)
        assert tighter["stop_points"] == pytest.approx(-20.0)
        assert tighter["trigger_points"] == 35.0  # unchanged
        # atr_scale should NOT be in stored dict
        assert "atr_scale" not in tighter

    def test_tighter_stop_atr_respects_floor(self):
        """Tighter stop uses floor when ATR-scaled value is smaller."""
        from services.trading.trade_service import TradeService

        svc = MagicMock(spec=TradeService)
        tc = _make_time_context_with_atr(8.0)
        exit_settings = ExitSettings(
            stop_loss=StopLossSettings(
                initial=50.0,
                tighter=TighterStopSettings(
                    enabled=True,
                    stop_points=13.0,
                    trigger_points=35.0,
                    atr_scale=AtrScaleConfig(factor=1.0, period=14),
                ),
            )
        )
        result = TradeService._resolve_exit_settings_from_config(
            svc, exit_settings, 6000.0, "long", tc
        )
        # factor=1.0 * ATR=8.0 = 8.0 < floor=13.0 → use 13.0, stored loss-side (-)
        assert result["stop_loss"]["tighter"]["stop_points"] == pytest.approx(-13.0)

    def test_tighter_stop_no_atr_scale_unchanged(self):
        """Without atr_scale on tighter, stop_points stays fixed."""
        from services.trading.trade_service import TradeService

        svc = MagicMock(spec=TradeService)
        tc = _make_time_context_with_atr(20.0)
        exit_settings = ExitSettings(
            stop_loss=StopLossSettings(
                initial=50.0,
                tighter=TighterStopSettings(enabled=True, stop_points=13.0, trigger_points=35.0),
            )
        )
        result = TradeService._resolve_exit_settings_from_config(
            svc, exit_settings, 6000.0, "long", tc
        )
        assert result["stop_loss"]["tighter"]["stop_points"] == pytest.approx(13.0)
