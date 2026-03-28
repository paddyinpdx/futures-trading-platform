"""
Backtest Qualification Batch State

In-memory accumulator for qualification records during backtest runs.
Same pattern as the trade cache in repositories/trades.py — accumulates
entries in memory, flushed to DB at end of each backtest day.

This module owns the state and pure accessors. The DB flush lives in
repositories/alerts.py (flush_qual_batch) since it requires I/O.
"""

from __future__ import annotations

from uuid import UUID

# Type alias for batch entries:
# (alert_id, details_json, trace_json, skip_reason, backtest_run_id)
QualBatchEntry = tuple[UUID, str, str | None, str | None, UUID | None]

# Type alias for full qualification metadata:
# (source, action, skip_reason, date_str)
QualMetaEntry = tuple[str, str, str | None, str]

# =============================================================================
# State
# =============================================================================
_qual_batch_enabled: bool = False
_qual_batch: list[QualBatchEntry] = []

# Full qualification outcome tracking — records ALL outcomes (trade, skip, exit_only)
# not just those in _qual_batch (which excludes action="trade" for FK reasons).
_qual_outcomes: list[QualMetaEntry] | None = None


# =============================================================================
# Lifecycle
# =============================================================================
def enable_qual_batch_mode() -> None:
    """Enable qualification batch mode for backtests."""
    global _qual_batch_enabled, _qual_batch, _qual_outcomes
    _qual_batch_enabled = True
    _qual_batch = []
    _qual_outcomes = []


def disable_qual_batch_mode() -> None:
    """Disable qualification batch mode and clear pending entries."""
    global _qual_batch_enabled, _qual_batch, _qual_outcomes
    _qual_batch_enabled = False
    _qual_batch = []
    _qual_outcomes = None


# =============================================================================
# Queries
# =============================================================================
def is_qual_batch_enabled() -> bool:
    """Check if qualification batch mode is active."""
    return _qual_batch_enabled


def get_qual_batch_size() -> int:
    """Get the number of pending qualification entries."""
    return len(_qual_batch)


def get_full_qual_snapshot() -> list[QualMetaEntry]:
    """Return ALL qualification outcomes as (source, action, skip_reason, date_str) tuples.

    Unlike get_qual_batch_snapshot() which only has skip/exit_only entries,
    this includes action="trade" outcomes too — giving the full qualification funnel.
    """
    if _qual_outcomes is None:
        return []
    return list(_qual_outcomes)


# =============================================================================
# Mutations
# =============================================================================
def record_qual_outcome(source: str, action: str, skip_reason: str | None, date_str: str) -> None:
    """Record the full qualification outcome for an alert.

    Called from the alert subscriber for EVERY alert processed during backtest
    (trade, skip, and exit_only), so stats can show the full qualification funnel.
    """
    if _qual_outcomes is not None:
        _qual_outcomes.append((source, action, skip_reason, date_str))


def append_to_qual_batch(entry: QualBatchEntry) -> None:
    """Add a qualification entry to the batch."""
    _qual_batch.append(entry)


def drain_qual_batch() -> list[QualBatchEntry]:
    """Return all pending entries and clear the batch.

    Used by flush_qual_batch() in repositories/alerts.py to get entries
    for DB insertion.
    """
    global _qual_batch
    entries = _qual_batch
    _qual_batch = []
    return entries
