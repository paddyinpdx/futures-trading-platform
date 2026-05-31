"""Active-monitor registry for the HTFMR pending-setup state check.

Holds a reference to the live `HTFMRTriggerMonitor` so the backtest loop can
ask "are there setups awaiting price bars?" — needed by the price-event skip
optimization (a pure-HTFMR profile has no open trades until a trigger fires,
so the loop must keep publishing ticks while setups are pending).

This lives in its own dependency-free module on purpose: the backtester is
forbidden (import-linter) from importing `repositories.*`, which the trigger
`monitor` does. Keeping the state check here lets `services.backtesting`
depend only on this query, not on the DB-touching trigger machinery. The
monitor is referenced via a structural Protocol so this module imports
nothing from `monitor`.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Optional, Protocol


class _PendingSetupSource(Protocol):
    """Structural view of the bit of HTFMRTriggerMonitor this module needs."""

    def active_setups(self, ticker: Optional[str] = None) -> Sequence[object]: ...


_active_monitor: Optional[_PendingSetupSource] = None


def set_active_monitor(monitor: _PendingSetupSource) -> None:
    """Register the monitor as the active singleton for `has_pending_setups`."""
    global _active_monitor
    _active_monitor = monitor


def has_pending_setups() -> bool:
    """True if the active HTFMR monitor has any setups awaiting price bars.

    False when no monitor is registered (live mode without HTFMR enabled,
    tests that don't wire HTFMR, etc.).
    """
    return _active_monitor is not None and bool(_active_monitor.active_setups())
