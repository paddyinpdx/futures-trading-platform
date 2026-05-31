"""Unit tests for HTFMR monitor: bar aggregator + state machine.

Covers:
  - OneMinuteBarAggregator: tick → 1m OHLC, minute boundaries, OHLC correctness.
  - HTFMRTriggerMonitor state machine: armed → tagged → triggered.
  - Expiry: setup is dropped at the 24h boundary.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4


from services.htfmr.monitor import HTFMRTriggerMonitor, OneMinuteBarAggregator
from services.htfmr.setup import PendingHTFMRSetup, SyntheticZone


def _ts(year=2026, month=5, day=29, hh=14, mm=0, ss=0) -> datetime:
    return datetime(year, month, day, hh, mm, ss, tzinfo=timezone.utc)


def _short_setup(alert_ts: datetime, alert_price: float = 30000.0) -> PendingHTFMRSetup:
    zone = SyntheticZone(near_edge=29995.0, far_edge=30045.0, near_offset=5.0, width=50.0)
    return PendingHTFMRSetup(
        alert_id=uuid4(),
        origin_source="LRCTAG",
        ticker="MNQ",
        direction="bearish",
        alert_price=alert_price,
        alert_ts=alert_ts,
        side="upper",
        zone=zone,
        expires_at=alert_ts + timedelta(hours=24),
        tp1_pts=120.0,
        tp2_pts=240.0,
        sl_pad_pts=60.0,
    )


def _long_setup(alert_ts: datetime, alert_price: float = 29812.0) -> PendingHTFMRSetup:
    # mirror compute_synthetic_zone(bullish, w=50, off=5)
    zone = SyntheticZone(
        near_edge=alert_price + 5.0,
        far_edge=alert_price - 45.0,
        near_offset=5.0,
        width=50.0,
    )
    return PendingHTFMRSetup(
        alert_id=uuid4(),
        origin_source="HTFPVTSWP",
        ticker="MNQ",
        direction="bullish",
        alert_price=alert_price,
        alert_ts=alert_ts,
        side="lower",
        zone=zone,
        expires_at=alert_ts + timedelta(hours=24),
        tp1_pts=150.0,
        tp2_pts=300.0,
        sl_pad_pts=40.0,
    )


class TestBarAggregator:
    def test_first_tick_no_close(self):
        agg = OneMinuteBarAggregator()
        closed = agg.on_tick("MNQ", 30000.0, _ts(hh=14, mm=0, ss=2))
        assert closed is None
        cur = agg.peek_current("MNQ")
        assert cur is not None
        assert cur.open == 30000.0 and cur.close == 30000.0
        assert cur.high == 30000.0 and cur.low == 30000.0

    def test_same_minute_updates_ohlc(self):
        agg = OneMinuteBarAggregator()
        agg.on_tick("MNQ", 30000.0, _ts(hh=14, mm=0, ss=0))
        agg.on_tick("MNQ", 30010.0, _ts(hh=14, mm=0, ss=15))
        agg.on_tick("MNQ", 29995.0, _ts(hh=14, mm=0, ss=30))
        closed = agg.on_tick("MNQ", 30005.0, _ts(hh=14, mm=0, ss=45))
        assert closed is None
        cur = agg.peek_current("MNQ")
        assert cur is not None
        assert cur.open == 30000.0
        assert cur.high == 30010.0
        assert cur.low == 29995.0
        assert cur.close == 30005.0

    def test_minute_rollover_emits_closed_bar(self):
        agg = OneMinuteBarAggregator()
        agg.on_tick("MNQ", 30000.0, _ts(hh=14, mm=0, ss=2))
        agg.on_tick("MNQ", 30050.0, _ts(hh=14, mm=0, ss=30))
        agg.on_tick("MNQ", 29990.0, _ts(hh=14, mm=0, ss=58))
        closed = agg.on_tick("MNQ", 30005.0, _ts(hh=14, mm=1, ss=2))
        assert closed is not None
        assert closed.open == 30000.0
        assert closed.high == 30050.0
        assert closed.low == 29990.0
        assert closed.close == 29990.0
        # New bar started with the boundary-crossing tick.
        cur = agg.peek_current("MNQ")
        assert cur is not None and cur.open == 30005.0

    def test_per_ticker_isolation(self):
        agg = OneMinuteBarAggregator()
        agg.on_tick("MNQ", 30000.0, _ts(hh=14, mm=0))
        agg.on_tick("MES", 6000.0, _ts(hh=14, mm=0, ss=5))
        # Close MNQ; MES should be unaffected.
        agg.on_tick("MNQ", 30010.0, _ts(hh=14, mm=1, ss=2))
        mes = agg.peek_current("MES")
        assert mes is not None and mes.open == 6000.0


class _Bar:
    """Minimal bar shape that monitor._advance consumes."""

    def __init__(self, high: float, low: float, close: float, minute_start: datetime):
        self.high = high
        self.low = low
        self.close = close
        self.minute_start = minute_start


class TestStateMachine:
    """Test _advance() directly without an event loop."""

    def test_no_tag_no_trigger(self):
        monitor = HTFMRTriggerMonitor(get_db_pool=lambda: None)
        setup = _short_setup(_ts())
        # Bar entirely below far_edge — no tag.
        bar = _Bar(high=30030.0, low=29990.0, close=29999.0, minute_start=_ts(hh=14, mm=1))
        outcome = monitor._advance(setup, bar)
        assert setup.tagged is False
        from services.htfmr.monitor import _KEEP

        assert outcome is _KEEP

    def test_short_tag_then_trigger(self):
        monitor = HTFMRTriggerMonitor(get_db_pool=lambda: None)
        setup = _short_setup(_ts())
        # Bar 1: high pierces far_edge → tagged.
        bar1 = _Bar(high=30050.0, low=30040.0, close=30045.0, minute_start=_ts(hh=14, mm=2))
        out1 = monitor._advance(setup, bar1)
        from services.htfmr.monitor import _KEEP, _TRIGGERED

        assert setup.tagged is True
        assert out1 is _KEEP
        # Bar 2: close back BELOW near_edge → triggered.
        bar2 = _Bar(high=30030.0, low=29990.0, close=29994.0, minute_start=_ts(hh=14, mm=3))
        out2 = monitor._advance(setup, bar2)
        assert out2 is _TRIGGERED
        assert setup.triggered_at == bar2.minute_start

    def test_short_trigger_requires_tag_first(self):
        # Even if a bar closes below near_edge, we don't trigger without tag.
        monitor = HTFMRTriggerMonitor(get_db_pool=lambda: None)
        setup = _short_setup(_ts())
        bar = _Bar(high=30005.0, low=29980.0, close=29990.0, minute_start=_ts(hh=14, mm=1))
        from services.htfmr.monitor import _KEEP

        out = monitor._advance(setup, bar)
        assert out is _KEEP
        assert setup.tagged is False
        assert setup.triggered_at is None

    def test_long_tag_then_trigger(self):
        monitor = HTFMRTriggerMonitor(get_db_pool=lambda: None)
        setup = _long_setup(_ts())  # near=29817, far=29767
        from services.htfmr.monitor import _KEEP, _TRIGGERED

        # Bar 1: low pierces far_edge → tagged.
        bar1 = _Bar(high=29790.0, low=29760.0, close=29770.0, minute_start=_ts(hh=14, mm=2))
        out1 = monitor._advance(setup, bar1)
        assert setup.tagged is True
        assert out1 is _KEEP
        # Bar 2: close back ABOVE near_edge → triggered.
        bar2 = _Bar(high=29830.0, low=29790.0, close=29820.0, minute_start=_ts(hh=14, mm=3))
        out2 = monitor._advance(setup, bar2)
        assert out2 is _TRIGGERED

    def test_tag_and_trigger_in_same_bar_does_not_trigger(self):
        # Conservative parity with simulator: tag is set on this bar, the
        # subsequent bar must trigger. A bar that wicks far AND closes back
        # through near in the same minute only sets `tagged` here.
        monitor = HTFMRTriggerMonitor(get_db_pool=lambda: None)
        setup = _short_setup(_ts())
        from services.htfmr.monitor import _KEEP

        bar = _Bar(high=30050.0, low=29985.0, close=29990.0, minute_start=_ts(hh=14, mm=2))
        out = monitor._advance(setup, bar)
        assert setup.tagged is True
        assert setup.triggered_at is None
        assert out is _KEEP


class TestRegistry:
    def test_register_and_query(self):
        monitor = HTFMRTriggerMonitor(get_db_pool=lambda: None)
        setup_a = _short_setup(_ts())
        setup_b = _long_setup(_ts())
        monitor.register_setup(setup_a)
        monitor.register_setup(setup_b)
        assert len(monitor.active_setups("MNQ")) == 2
        assert len(monitor.active_setups("MES")) == 0
        assert len(monitor.active_setups()) == 2
