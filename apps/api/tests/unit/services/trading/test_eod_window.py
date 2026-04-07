"""
Tests for EOD window computation.

EOD (end of day) is the RTH close window: 12:59–15:00 PT.
Outside this window — including the overnight session — is_eod must be False.
"""

from datetime import time

import pytest

from constants.market import MAINTENANCE_END

# Reproduce the is_eod computation from trade_monitoring_service.py
EOD_EXIT_TIME = time(12, 59)  # 1 min before MARKET_CLOSE (13:00)
SESSION_BOUNDARY = time(int(MAINTENANCE_END.split(":")[0]), int(MAINTENANCE_END.split(":")[1]))


def is_eod_window(check_time: time) -> bool:
    """Mirror of the is_eod computation in TradeMonitoringService.check_exits()."""
    return EOD_EXIT_TIME <= check_time < SESSION_BOUNDARY


class TestEODWindow:
    """is_eod must be True only during the RTH close window (12:59–15:00 PT)."""

    @pytest.mark.parametrize(
        "t",
        [
            time(12, 59),  # Exactly at EOD exit time
            time(13, 0),  # Market close
            time(13, 30),  # Mid-afternoon
            time(14, 14),  # Just before maintenance
            time(14, 59),  # Just before session boundary
        ],
    )
    def test_eod_window_is_true(self, t):
        assert is_eod_window(t) is True

    @pytest.mark.parametrize(
        "t",
        [
            time(6, 30),  # Market open
            time(9, 0),  # Mid-morning
            time(12, 58),  # 1 minute before EOD
            time(15, 0),  # Session boundary (next session starts)
            time(15, 1),  # Just after session boundary
            time(18, 31),  # Overnight session (the bug scenario)
            time(20, 0),  # Evening
            time(23, 59),  # Late night
            time(0, 0),  # Midnight
            time(3, 0),  # Early morning
        ],
    )
    def test_eod_window_is_false(self, t):
        assert is_eod_window(t) is False

    def test_boundary_exact_eod_exit_time(self):
        """12:59 PT is the first minute of the EOD window."""
        assert is_eod_window(time(12, 59)) is True
        assert is_eod_window(time(12, 58)) is False

    def test_boundary_session_start(self):
        """15:00 PT is the next session — no longer EOD."""
        assert is_eod_window(time(14, 59)) is True
        assert is_eod_window(time(15, 0)) is False
