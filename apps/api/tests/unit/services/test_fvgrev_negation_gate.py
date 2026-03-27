"""
FVGREV Power Candle Negation Gate Tests

Tests the _check_power_candle_negation function which blocks FVGREV alerts
when an outsized 1H candle's body is negated by opposite-direction candles.

Includes real scenarios from MNQ 1H charts (Mar 2026).
"""

import pytest
from datetime import datetime, timedelta

pydantic = pytest.importorskip("pydantic", reason="pydantic required")

from constants.market import PT_TZ
from services.trading._qualification import _check_power_candle_negation

PT = PT_TZ


def _dt(month: int, day: int, hour: int, minute: int = 0) -> datetime:
    """Create a PT-localized datetime in 2026."""
    return PT.localize(datetime(2026, month, day, hour, minute))


def _ticks_from_candles(
    candles: list[tuple[datetime, float, float, float, float]],
) -> list[tuple[datetime, float]]:
    """Build synthetic tick data from 1H OHLC candles.

    Each candle is (bar_start_time, open, high, low, close).
    Generates 4 ticks per candle spread across the hour.
    """
    ticks: list[tuple[datetime, float]] = []
    for bar_start, o, h, l, c in candles:
        ticks.append((bar_start + timedelta(minutes=1), o))
        ticks.append((bar_start + timedelta(minutes=20), h))
        ticks.append((bar_start + timedelta(minutes=40), l))
        ticks.append((bar_start + timedelta(minutes=59), c))
    return ticks


def _small_on_context(day: int = 23) -> list[tuple[datetime, float, float, float, float]]:
    """10 small body candles during ON session (16:00-01:00) for lookback context.

    Body ~15 pts each (MNQ). Starts on given day at 16:00 PT.
    """
    return [
        (_dt(3, day, 16 + i), 24000.0 + i * 5, 24020.0 + i * 5, 23995.0 + i * 5, 24015.0 + i * 5)
        for i in range(8)  # 16:00 - 23:00
    ] + [
        (_dt(3, day + 1, i), 24040.0 + i * 5, 24060.0 + i * 5, 24035.0 + i * 5, 24055.0 + i * 5)
        for i in range(2)  # 00:00 - 01:00
    ]


# ============================================================================
# REAL SCENARIO: MNQ Mar 24 2026 — green midnight candle negated by 01:00 red
# ============================================================================
class TestRealMar24MidnightCandle:
    """Real MNQ data from Mar 24, 2026 ON session.

    From debug logs:
      23:00 bar: large green, body=115.25
      00:00 bar: O=24377 H=24507 L=24371.5 C=24467.25 (green, body=90.25)
      01:00 bar: O=24466.5 H=24491.25 L=24361.75 C=24377 (red, body=89.5)
    Near-miss: red body (89.5) barely < green body (90.25).
    """

    @pytest.fixture
    def candles(self):
        # Previous ON bars (lookback context) — small bodies
        ctx = [
            (_dt(3, 23, 18), 24250.0, 24280.0, 24240.0, 24260.0),  # body=10
            (_dt(3, 23, 19), 24260.0, 24290.0, 24250.0, 24270.0),  # body=10
            (_dt(3, 23, 20), 24270.0, 24300.0, 24260.0, 24280.0),  # body=10
            (_dt(3, 23, 21), 24280.0, 24310.0, 24270.0, 24295.0),  # body=15
            (_dt(3, 23, 22), 24295.0, 24330.0, 24285.0, 24310.0),  # body=15
            (_dt(3, 23, 23), 24310.0, 24430.0, 24300.0, 24425.25),  # body=115.25 (big green)
            # The midnight candle (power candle candidate)
            (_dt(3, 24, 0), 24377.0, 24507.0, 24371.5, 24467.25),  # body=90.25 (green)
            # The 01:00 candle (potential negation)
            (_dt(3, 24, 1), 24466.5, 24491.25, 24361.75, 24377.0),  # body=89.5 (red)
            (_dt(3, 24, 2), 24378.75, 24430.0, 24304.5, 24420.5),  # body=41.75 (green)
        ]
        return ctx

    def test_near_miss_does_not_block(self, candles):
        """Red body 89.5 < green body 90.25 — single-bar negation fails."""
        ticks = _ticks_from_candles(candles)
        alert_time = _dt(3, 24, 2, 30)
        result = _check_power_candle_negation(ticks, alert_time, "bullish", "MNQ")
        assert result is None

    def test_slightly_larger_negation_does_block(self, candles):
        """If the red bar body were >= the green body, it should block bullish."""
        modified = list(candles)
        # Make the 01:00 red candle body=93 (>90.25)
        modified[7] = (_dt(3, 24, 1), 24470.0, 24491.25, 24361.75, 24377.0)
        ticks = _ticks_from_candles(modified)
        alert_time = _dt(3, 24, 2, 30)
        result = _check_power_candle_negation(ticks, alert_time, "bullish", "MNQ")
        assert result is not None
        assert "blocks bullish" in result

    def test_does_not_block_bearish_when_green_negated(self, candles):
        """Green candle negated blocks bullish, NOT bearish."""
        modified = list(candles)
        modified[7] = (_dt(3, 24, 1), 24470.0, 24491.25, 24361.75, 24377.0)
        ticks = _ticks_from_candles(modified)
        alert_time = _dt(3, 24, 2, 30)
        result = _check_power_candle_negation(ticks, alert_time, "bearish", "MNQ")
        assert result is None


# ============================================================================
# SYNTHETIC SCENARIOS
# ============================================================================
class TestSingleBarNegation:
    """Case A: power candle negated by the very next bar."""

    def test_green_power_candle_negated_blocks_bullish(self):
        """Big green candle followed by bigger red → blocks bullish FVGREV."""
        candles = _small_on_context() + [
            (_dt(3, 24, 2), 24100.0, 24210.0, 24095.0, 24200.0),  # green, body=100
            (_dt(3, 24, 3), 24200.0, 24210.0, 24080.0, 24090.0),  # red, body=110 (>100)
        ]
        ticks = _ticks_from_candles(candles)
        alert_time = _dt(3, 24, 4)
        result = _check_power_candle_negation(ticks, alert_time, "bullish", "MNQ")
        assert result is not None
        assert "Green" in result
        assert "blocks bullish" in result

    def test_red_power_candle_negated_blocks_bearish(self):
        """Big red candle followed by bigger green → blocks bearish FVGREV."""
        candles = _small_on_context() + [
            (_dt(3, 24, 2), 24200.0, 24210.0, 24090.0, 24100.0),  # red, body=100
            (_dt(3, 24, 3), 24100.0, 24220.0, 24095.0, 24210.0),  # green, body=110 (>100)
        ]
        ticks = _ticks_from_candles(candles)
        alert_time = _dt(3, 24, 4)
        result = _check_power_candle_negation(ticks, alert_time, "bearish", "MNQ")
        assert result is not None
        assert "Red" in result
        assert "blocks bearish" in result

    def test_same_direction_continuation_does_not_trigger(self):
        """Big green followed by big green is NOT negation."""
        candles = _small_on_context() + [
            (_dt(3, 24, 2), 24100.0, 24210.0, 24095.0, 24200.0),  # green, body=100
            (_dt(3, 24, 3), 24200.0, 24310.0, 24195.0, 24300.0),  # green, body=100
        ]
        ticks = _ticks_from_candles(candles)
        alert_time = _dt(3, 24, 4)
        result = _check_power_candle_negation(ticks, alert_time, "bullish", "MNQ")
        assert result is None


class TestTwoBarNegation:
    """Case B: power candle negated by cumulative body of next 2 bars."""

    def test_two_red_bars_negate_green_power_candle(self):
        """Green 100pt body, then two red bars totaling 115 → blocks bullish."""
        candles = _small_on_context() + [
            (_dt(3, 24, 2), 24100.0, 24210.0, 24095.0, 24200.0),  # green, body=100
            (_dt(3, 24, 3), 24200.0, 24205.0, 24140.0, 24145.0),  # red, body=55
            (_dt(3, 24, 4), 24145.0, 24150.0, 24080.0, 24085.0),  # red, body=60 (55+60=115)
        ]
        ticks = _ticks_from_candles(candles)
        alert_time = _dt(3, 24, 5)
        result = _check_power_candle_negation(ticks, alert_time, "bullish", "MNQ")
        assert result is not None
        assert "2 bars" in result

    def test_two_bars_insufficient_body_passes(self):
        """Green 100pt body, two red bars totaling only 75 → not enough."""
        candles = _small_on_context() + [
            (_dt(3, 24, 2), 24100.0, 24210.0, 24095.0, 24200.0),  # green, body=100
            (_dt(3, 24, 3), 24200.0, 24205.0, 24160.0, 24165.0),  # red, body=35
            (_dt(3, 24, 4), 24165.0, 24170.0, 24120.0, 24125.0),  # red, body=40 (35+40=75)
        ]
        ticks = _ticks_from_candles(candles)
        alert_time = _dt(3, 24, 5)
        result = _check_power_candle_negation(ticks, alert_time, "bullish", "MNQ")
        assert result is None

    def test_mixed_direction_only_counts_opposing(self):
        """Green power, then green+red. Only red counts toward negation."""
        candles = _small_on_context() + [
            (_dt(3, 24, 2), 24100.0, 24210.0, 24095.0, 24200.0),  # green, body=100
            (_dt(3, 24, 3), 24200.0, 24260.0, 24195.0, 24250.0),  # green, body=50 (ignored)
            (_dt(3, 24, 4), 24250.0, 24255.0, 24140.0, 24145.0),  # red, body=105
        ]
        ticks = _ticks_from_candles(candles)
        alert_time = _dt(3, 24, 5)
        result = _check_power_candle_negation(ticks, alert_time, "bullish", "MNQ")
        assert result is not None
        assert "2 bars" in result


class TestMinBodyThreshold:
    """Gate should not trigger for small candles even if 'negated'."""

    def test_small_candle_below_min_body_passes(self):
        """80pt body on MNQ (< 90pt min) should not trigger even if negated."""
        candles = _small_on_context() + [
            (_dt(3, 24, 2), 24100.0, 24185.0, 24095.0, 24180.0),  # green, body=80
            (_dt(3, 24, 3), 24180.0, 24185.0, 24090.0, 24095.0),  # red, body=85
        ]
        ticks = _ticks_from_candles(candles)
        alert_time = _dt(3, 24, 4)
        result = _check_power_candle_negation(ticks, alert_time, "bullish", "MNQ")
        assert result is None

    def test_mes_uses_lower_threshold(self):
        """MES min body is 36 pts (not 90). A 40pt candle qualifies."""
        ctx = [
            (_dt(3, 23, 16 + i), 6000.0 + i, 6005.0 + i, 5998.0 + i, 6002.0 + i) for i in range(8)
        ] + [(_dt(3, 24, i), 6040.0 + i, 6045.0 + i, 6038.0 + i, 6042.0 + i) for i in range(2)]
        candles = ctx + [
            (_dt(3, 24, 2), 6000.0, 6045.0, 5998.0, 6040.0),  # green, body=40 (>36)
            (_dt(3, 24, 3), 6040.0, 6045.0, 5995.0, 5998.0),  # red, body=42
        ]
        ticks = _ticks_from_candles(candles)
        alert_time = _dt(3, 24, 4)
        result = _check_power_candle_negation(ticks, alert_time, "bullish", "MES")
        assert result is not None


class TestMinMultipleFilter:
    """Power candle must be >= 1.5x average body of lookback bars."""

    def test_chop_similar_sized_candles_passes(self):
        """All candles ~100pts body. 100pt 'power' is 1x avg, not 1.5x → passes."""
        big_context = [
            (
                _dt(3, 23, 16 + i),
                24000.0 + i * 10,
                24110.0 + i * 10,
                23995.0 + i * 10,
                24100.0 + i * 10,
            )
            for i in range(8)  # body=100 each
        ] + [
            (_dt(3, 24, i), 24080.0 + i * 10, 24190.0 + i * 10, 24075.0 + i * 10, 24180.0 + i * 10)
            for i in range(2)  # body=100 each
        ]
        candles = big_context + [
            (_dt(3, 24, 2), 24300.0, 24410.0, 24295.0, 24400.0),  # green, body=100
            (_dt(3, 24, 3), 24400.0, 24405.0, 24290.0, 24295.0),  # red, body=105
        ]
        ticks = _ticks_from_candles(candles)
        alert_time = _dt(3, 24, 4)
        result = _check_power_candle_negation(ticks, alert_time, "bullish", "MNQ")
        assert result is None

    def test_outsized_vs_small_lookback_triggers(self):
        """Lookback avg ~15pts, power candle 100pts (~6.7x) → triggers."""
        candles = _small_on_context() + [
            (_dt(3, 24, 2), 24100.0, 24210.0, 24095.0, 24200.0),  # green, body=100
            (_dt(3, 24, 3), 24200.0, 24210.0, 24090.0, 24095.0),  # red, body=105
        ]
        ticks = _ticks_from_candles(candles)
        alert_time = _dt(3, 24, 4)
        result = _check_power_candle_negation(ticks, alert_time, "bullish", "MNQ")
        assert result is not None


class TestSessionScoping:
    """Block only applies within the session where negation completed."""

    def test_negation_in_on_session_blocks_on_alert(self):
        """Negation at 02:00-03:00 ON → blocks FVGREV at 04:00 ON."""
        candles = _small_on_context() + [
            (_dt(3, 24, 2), 24100.0, 24210.0, 24095.0, 24200.0),  # green, body=100
            (_dt(3, 24, 3), 24200.0, 24210.0, 24080.0, 24090.0),  # red, body=110
        ]
        ticks = _ticks_from_candles(candles)
        alert_time = _dt(3, 24, 4)
        result = _check_power_candle_negation(ticks, alert_time, "bullish", "MNQ")
        assert result is not None

    def test_on_negation_does_not_block_rth_alert(self):
        """Negation at 02:00-03:00 ON → does NOT block at 08:00 RTH."""
        candles = _small_on_context() + [
            (_dt(3, 24, 2), 24100.0, 24210.0, 24095.0, 24200.0),  # green, body=100
            (_dt(3, 24, 3), 24200.0, 24210.0, 24080.0, 24090.0),  # red, body=110
            # Fill hours 4-7 with small candles
            (_dt(3, 24, 4), 24090.0, 24100.0, 24085.0, 24095.0),
            (_dt(3, 24, 5), 24095.0, 24105.0, 24090.0, 24100.0),
            (_dt(3, 24, 6), 24100.0, 24110.0, 24095.0, 24105.0),
            (_dt(3, 24, 7), 24105.0, 24115.0, 24100.0, 24110.0),
        ]
        ticks = _ticks_from_candles(candles)
        alert_time = _dt(3, 24, 8)  # RTH
        result = _check_power_candle_negation(ticks, alert_time, "bullish", "MNQ")
        assert result is None

    def test_cross_session_spanning_on_to_rth(self):
        """Power candle at 05:00 ON, negated at 06:30 RTH → blocks RTH."""
        candles = _small_on_context() + [
            (_dt(3, 24, 5), 24100.0, 24210.0, 24095.0, 24200.0),  # green, body=100
            (_dt(3, 24, 6), 24200.0, 24210.0, 24080.0, 24090.0),  # red, body=110 (crosses into RTH)
        ]
        ticks = _ticks_from_candles(candles)
        alert_time = _dt(3, 24, 8)  # RTH alert
        result = _check_power_candle_negation(ticks, alert_time, "bullish", "MNQ")
        assert result is not None


class TestEdgeCases:
    """Edge cases and boundary conditions."""

    def test_not_enough_candles_passes(self):
        """< 3 completed candles → permissive pass."""
        candles = [(_dt(3, 24, 7), 24100.0, 24210.0, 24095.0, 24200.0)]
        ticks = _ticks_from_candles(candles)
        alert_time = _dt(3, 24, 9)
        result = _check_power_candle_negation(ticks, alert_time, "bullish", "MNQ")
        assert result is None

    def test_empty_price_series_passes(self):
        """No ticks at all → passes."""
        result = _check_power_candle_negation([], _dt(3, 24, 8), "bullish", "MNQ")
        assert result is None

    def test_doji_not_treated_as_power_candle(self):
        """Doji (body near 0) never qualifies as power candle."""
        candles = _small_on_context() + [
            (_dt(3, 24, 2), 24100.0, 24200.0, 24050.0, 24101.0),  # doji, body=1
            (_dt(3, 24, 3), 24101.0, 24110.0, 24000.0, 24005.0),  # red, body=96
        ]
        ticks = _ticks_from_candles(candles)
        alert_time = _dt(3, 24, 4)
        result = _check_power_candle_negation(ticks, alert_time, "bullish", "MNQ")
        assert result is None
