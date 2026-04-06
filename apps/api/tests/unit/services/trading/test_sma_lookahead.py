"""
Tests that SMA and BB %B lookups in backtest mode respect candle boundaries.

SMA values are stored with the candle START timestamp (e.g., 13:40:00), but
include data through the end of the candle (13:40:59). In live mode, the value
isn't available until the first tick of the next minute (~13:41:xx). The backtest
bisect lookup must enforce the same constraint — otherwise it's look-ahead bias.

Same applies to BB %B on 5-minute candles.
"""

from datetime import datetime

import pytz

from context.time import TimeContext

UTC = pytz.UTC


def _make_time_context(
    sma_data: list[tuple[datetime, float]] | None = None,
    bb_data: list[tuple[datetime, float]] | None = None,
) -> TimeContext:
    """Build a minimal TimeContext with SMA and/or BB %B data."""
    return TimeContext(
        ticker="MNQ",
        prices=[],
        levels=[],
        zones=[],
        sma_1m_200=sma_data or [],
        bb_pctb=bb_data or [],
    )


class TestSmaLookAheadPrevention:
    """SMA values should only be visible after the 1-minute candle closes."""

    def _make_sma_context(self) -> TimeContext:
        """Create context with SMA values at known minute boundaries."""
        sma_data = [
            (datetime(2026, 3, 15, 13, 38, tzinfo=UTC), 24500.0),
            (datetime(2026, 3, 15, 13, 39, tzinfo=UTC), 24510.0),
            (datetime(2026, 3, 15, 13, 40, tzinfo=UTC), 24520.0),
            (datetime(2026, 3, 15, 13, 41, tzinfo=UTC), 24530.0),
        ]
        return _make_time_context(sma_data=sma_data)

    def test_sma_not_visible_during_candle(self):
        """At 13:40:30, the 13:40 SMA should NOT be visible (candle not closed)."""
        from bisect import bisect_right

        tc = self._make_sma_context()
        tc.current_time = datetime(2026, 3, 15, 13, 40, 30, tzinfo=UTC)

        idx = bisect_right(tc._sma_1m_200_ts, tc.current_time) - 1
        if idx >= 0:
            visible_ts = tc.sma_1m_200[idx][0]
            # The 13:40 candle is NOT closed yet at 13:40:30 — must not be visible
            assert visible_ts < datetime(2026, 3, 15, 13, 40, tzinfo=UTC), (
                f"Look-ahead: SMA at {visible_ts} visible at 13:40:30 (candle hasn't closed yet)"
            )

    def test_sma_visible_after_candle_closes(self):
        """At 13:41:00, the 13:40 SMA should be the latest visible value."""
        from bisect import bisect_right

        tc = self._make_sma_context()
        tc.current_time = datetime(2026, 3, 15, 13, 41, 0, tzinfo=UTC)

        idx = bisect_right(tc._sma_1m_200_ts, tc.current_time) - 1
        assert idx >= 0
        # The 13:40 candle closed at 13:41:00, so its SMA should now be visible.
        # The 13:41 candle is still open, so its SMA should NOT be visible.
        visible_ts = tc.sma_1m_200[idx][0]
        visible_value = tc.sma_1m_200[idx][1]
        assert visible_ts == datetime(2026, 3, 15, 13, 40, tzinfo=UTC)
        assert visible_value == 24520.0, (
            f"At 13:41:00, the 13:40 SMA (24520.0) should be visible, got {visible_value}"
        )

    def test_sma_at_exact_candle_start_sees_previous(self):
        """At exactly 13:40:00, only the 13:39 SMA should be visible."""
        from bisect import bisect_right

        tc = self._make_sma_context()
        tc.current_time = datetime(2026, 3, 15, 13, 40, 0, tzinfo=UTC)

        idx = bisect_right(tc._sma_1m_200_ts, tc.current_time) - 1
        if idx >= 0:
            visible_ts = tc.sma_1m_200[idx][0]
            assert visible_ts <= datetime(2026, 3, 15, 13, 39, tzinfo=UTC), (
                f"At 13:40:00, should see at most the 13:39 SMA, not {visible_ts}"
            )


class TestBbPctbLookAheadPrevention:
    """BB %B values should only be visible after the 5-minute candle closes."""

    def _make_bb_context(self) -> TimeContext:
        """Create context with BB %B values at known 5-minute boundaries."""
        bb_data = [
            (datetime(2026, 3, 15, 13, 30, tzinfo=UTC), 0.85),
            (datetime(2026, 3, 15, 13, 35, tzinfo=UTC), 0.90),
            (datetime(2026, 3, 15, 13, 40, tzinfo=UTC), 1.05),
            (datetime(2026, 3, 15, 13, 45, tzinfo=UTC), 0.95),
        ]
        return _make_time_context(bb_data=bb_data)

    def test_bb_not_visible_during_candle(self):
        """At 13:42:00, the 13:40 BB %B should NOT be visible (5m candle not closed)."""
        from bisect import bisect_right

        tc = self._make_bb_context()
        tc.current_time = datetime(2026, 3, 15, 13, 42, 0, tzinfo=UTC)

        cutoff_idx = bisect_right(tc._bb_pctb_ts, tc.current_time)
        # All visible values should have timestamps < 13:40 (the candle that
        # hasn't closed yet)
        visible = tc.bb_pctb[:cutoff_idx]
        for ts, _ in visible:
            assert ts < datetime(2026, 3, 15, 13, 40, tzinfo=UTC), (
                f"Look-ahead: BB %B at {ts} visible at 13:42:00 (5m candle hasn't closed yet)"
            )

    def test_bb_visible_after_candle_closes(self):
        """At 13:45:00, the 13:40 BB %B should be visible."""
        from bisect import bisect_right

        tc = self._make_bb_context()
        tc.current_time = datetime(2026, 3, 15, 13, 45, 0, tzinfo=UTC)

        cutoff_idx = bisect_right(tc._bb_pctb_ts, tc.current_time)
        visible = tc.bb_pctb[:cutoff_idx]
        visible_values = [v for _, v in visible]
        assert 1.05 in visible_values, "At 13:45:00, the 13:40 BB %B (1.05) should be visible"
