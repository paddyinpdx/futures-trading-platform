"""Direction-change closure source-filter resolution.

When a new trade opens, `TradeService._create_trade` closes any prior
opposing-direction trades that share the same "family" of alert sources.
This module owns the resolution from `(alert dict)` → `(source_filter,
reason)`.

Family policy:
  - HTFMR mechanism (signaled by `alert.metadata.htfmr`): closes opposing
    trades from either origin source (LRCTAG OR HTFPVTSWP). The HTFMR
    plan treats both origins as one category for direction-change.
  - FVGREV: closes opposing FVGREV trades only.
  - Everything else: returns `None` (close-all). Used for manual /
    operator-initiated trades where the closure scope can't be inferred.

`source_filter=None` means "close all opposing-direction trades regardless
of source". This is the legacy default and is what
`TradeRepository.close_opposing_trades` interprets when passed None.

Kept as a small module-level helper rather than inlined in
`_create_trade` because:
  1. It's pure — testable without TradeService initialization.
  2. The HTFMR branch is the most recently-added closure family and the
     `metadata.htfmr` signal is non-obvious from `alert_source` alone, so
     making the resolution explicit prevents regression.
"""

from __future__ import annotations

from typing import Mapping, Optional

# Direction-change closure spans both HTFMR origins — the same set the
# state machine uses for source-dedup. Single source of truth in the htfmr
# package so the two gates can't drift.
from services.htfmr.config import HTFMR_SOURCES


def resolve_close_opposing_source_filter(
    alert: Mapping[str, object],
) -> tuple[Optional[frozenset[str]], str]:
    """Decide which prior opposing trades to close for this new alert.

    Args:
        alert: The parsed alert dict. Inspects `source` and `metadata.htfmr`.

    Returns:
        (source_filter, reason).
          - source_filter: frozenset of source codes to scope the closure
            to, or None meaning "close all".
          - reason: stable label written to `trade_exits.exit_reason` /
            trade logs so the closure can be attributed in downstream
            analysis. Keep values lowercase + underscore-separated for
            consistency with other exit_reason labels.
    """
    alert_metadata = alert.get("metadata")
    is_htfmr = isinstance(alert_metadata, dict) and alert_metadata.get("htfmr") is not None
    if is_htfmr:
        # HTFMR mechanism — a long-side trigger should close prior
        # short-side HTFMR trades regardless of which origin source
        # spawned each one.
        return HTFMR_SOURCES, "htfmr_direction_change"

    alert_source = alert.get("source", "")
    if alert_source == "FVGREV":
        return frozenset({"FVGREV"}), "fvgrev_direction_change"

    # Unknown / manual: close all opposing-direction trades.
    return None, "direction_change"
