"""Unit tests for `services.htfmr.monitor.has_pending_setups`.

The BT replay loop in `services/backtesting/backtest_service.py` consults
this module-level callable to decide whether to skip a `PriceUpdatedEvent`
publication when no trades are open. Without it, pure-HTFMR profiles
(FVGREV disabled) starve the state machine — no ticks → no bar closes →
no trigger fires → no trade ever opens. The BT regression
"identical to FVGREV-only" was caused by the opposite condition (no monitor
registered, gate returned None).

Tests:
  - returns False when no monitor has been registered (cold start).
  - returns False when a monitor is registered but has no pending setups.
  - returns True when a registered monitor has one or more pending setups.
  - registration replaces the prior active monitor (last-wins).
  - cleanup utility unregisters the singleton.

Each test must restore the global to None on exit so it doesn't leak into
other test files. The `_reset_active_monitor` autouse fixture does that.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from services.htfmr import pending_registry as monitor_mod
from services.htfmr.monitor import HTFMRTriggerMonitor
from services.htfmr.pending_registry import (
    has_pending_setups,
    set_active_monitor as _set_active_monitor,
)
from services.htfmr.setup import PendingHTFMRSetup, SyntheticZone


@pytest.fixture(autouse=True)
def _reset_active_monitor():
    """Restore the module-level _active_monitor to None after each test.

    The singleton is process-wide state. Without this fixture, a monitor
    registered in one test would still be visible to the next, causing
    false-positive `has_pending_setups()` returns and ordering-dependent
    failures.
    """
    yield
    monitor_mod._active_monitor = None


def _make_setup() -> PendingHTFMRSetup:
    """Build a minimal PendingHTFMRSetup for registration testing.

    No state-machine activity here — just shape that `active_setups()`
    can return.
    """
    zone = SyntheticZone(near_edge=29995.0, far_edge=30045.0, near_offset=5.0, width=50.0)
    ts = datetime(2026, 5, 30, 14, 0, 0, tzinfo=timezone.utc)
    return PendingHTFMRSetup(
        alert_id=uuid4(),
        origin_source="LRCTAG",
        ticker="MNQ",
        direction="bearish",
        alert_price=30000.0,
        alert_ts=ts,
        side="upper",
        zone=zone,
        expires_at=ts + timedelta(hours=24),
        tp1_pts=120.0,
        tp2_pts=240.0,
        sl_pad_pts=60.0,
    )


class TestHasPendingSetups:
    def test_returns_false_when_no_monitor_registered(self) -> None:
        """Cold-start (e.g., live API process with HTFMR disabled in
        every profile, or unit tests that don't wire HTFMR) must return
        False — the BT loop uses this to fall through to the
        no-pending-trades path."""
        assert has_pending_setups() is False

    def test_returns_false_when_monitor_has_no_setups(self) -> None:
        """A registered-but-empty monitor must return False. This is the
        steady state in a BT before any alerts fire."""
        monitor = HTFMRTriggerMonitor(get_db_pool=lambda: None)
        _set_active_monitor(monitor)
        assert has_pending_setups() is False

    def test_returns_true_when_monitor_has_one_setup(self) -> None:
        """With a single pending setup registered, the BT loop must keep
        pumping price events to the state machine. This is the case the
        bug fix specifically targeted."""
        monitor = HTFMRTriggerMonitor(get_db_pool=lambda: None)
        monitor.register_setup(_make_setup())
        _set_active_monitor(monitor)
        assert has_pending_setups() is True

    def test_returns_true_with_multiple_setups_across_tickers(self) -> None:
        """active_setups() iterates all ticker buckets — verify the
        truthy check holds for multi-ticker registrations."""
        monitor = HTFMRTriggerMonitor(get_db_pool=lambda: None)
        s1 = _make_setup()
        s2 = _make_setup()
        s2.ticker = "MES"
        monitor.register_setup(s1)
        monitor.register_setup(s2)
        _set_active_monitor(monitor)
        # Sanity: monitor sees both tickers.
        assert len(monitor.active_setups()) == 2
        assert len(monitor.active_setups("MNQ")) == 1
        assert len(monitor.active_setups("MES")) == 1
        assert has_pending_setups() is True

    def test_registration_replaces_prior_monitor(self) -> None:
        """Backtest workers are per-process; live API has its own monitor.
        Registering a new monitor must replace the previous singleton so
        a stale empty monitor from a prior boot can't mask pending
        setups on the current one.
        """
        old_monitor = HTFMRTriggerMonitor(get_db_pool=lambda: None)
        old_monitor.register_setup(_make_setup())
        _set_active_monitor(old_monitor)
        assert has_pending_setups() is True

        # New monitor with no setups should make has_pending_setups False.
        new_monitor = HTFMRTriggerMonitor(get_db_pool=lambda: None)
        _set_active_monitor(new_monitor)
        assert has_pending_setups() is False

        # And vice versa: old monitor still has its setup, but no longer
        # the active singleton — registry shouldn't bleed.
        assert len(old_monitor.active_setups()) == 1
        assert len(new_monitor.active_setups()) == 0

    def test_emptying_active_setups_flips_result(self) -> None:
        """A monitor whose setups have all triggered or expired should
        flip back to has_pending_setups()=False without re-registration.
        Simulates the realistic lifecycle: register → tag → trigger → drop."""
        monitor = HTFMRTriggerMonitor(get_db_pool=lambda: None)
        setup = _make_setup()
        monitor.register_setup(setup)
        _set_active_monitor(monitor)
        assert has_pending_setups() is True

        # Simulate post-trigger / post-expiry cleanup.
        monitor._setups_by_ticker.clear()  # noqa: SLF001
        assert has_pending_setups() is False


class TestSingletonResetAcrossTests:
    """Verify the autouse fixture is correctly resetting state. If it
    weren't, this test (running after the others) would see a
    non-None _active_monitor on entry."""

    def test_singleton_is_none_at_test_start(self) -> None:
        """Fresh test must see no monitor registered — the autouse
        fixture has just cleared it from the previous test."""
        assert monitor_mod._active_monitor is None
        assert has_pending_setups() is False
