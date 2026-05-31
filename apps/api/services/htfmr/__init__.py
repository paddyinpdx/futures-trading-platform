"""HTF Mean Reversion (HTFMR) subsystem.

A state-machine layer over the existing LRCTAG / HTFPVTSWP trade alerts.
Both alerts fire IMMEDIATELY when the underlying band/pivot is tagged, but
the reversion trade we want fires LATER — after price wicks past the alert
into the deep test region of a synthetic zone, then closes back through the
near-edge.

This package houses the pending-setup dataclass, filter pipeline, 1m bar
aggregator, and trigger monitor. The subscriber lives in
`subscribers/htfmr_subscriber.py`.

See `plans/htfmr-implementation.md` for the full design.
"""

from .config import HTFMR_SOURCES, htfmr_source_settings_for
from .monitor import HTFMRTriggerMonitor, OneMinuteBarAggregator
from .setup import (
    PendingHTFMRSetup,
    SetupFilterReason,
    build_setup_from_alert,
    compute_synthetic_zone,
)

__all__ = [
    "HTFMR_SOURCES",
    "HTFMRTriggerMonitor",
    "OneMinuteBarAggregator",
    "PendingHTFMRSetup",
    "SetupFilterReason",
    "build_setup_from_alert",
    "compute_synthetic_zone",
    "htfmr_source_settings_for",
]
