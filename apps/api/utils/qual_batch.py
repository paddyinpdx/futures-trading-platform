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

# =============================================================================
# State
# =============================================================================
_qual_batch_enabled: bool = False
_qual_batch: list[QualBatchEntry] = []

# Parallel metadata: maps alert_id -> (source, date_str) for disqual breakdown stats.
# Populated by record_alert_meta() called from the alert subscriber during backtest.
_qual_alert_meta: dict[UUID, tuple[str, str]] | None = None


# =============================================================================
# Lifecycle
# =============================================================================
def enable_qual_batch_mode() -> None:
    """Enable qualification batch mode for backtests."""
    global _qual_batch_enabled, _qual_batch, _qual_alert_meta
    _qual_batch_enabled = True
    _qual_batch = []
    _qual_alert_meta = {}


def disable_qual_batch_mode() -> None:
    """Disable qualification batch mode and clear pending entries."""
    global _qual_batch_enabled, _qual_batch, _qual_alert_meta
    _qual_batch_enabled = False
    _qual_batch = []
    _qual_alert_meta = None


# =============================================================================
# Queries
# =============================================================================
def is_qual_batch_enabled() -> bool:
    """Check if qualification batch mode is active."""
    return _qual_batch_enabled


def get_qual_batch_size() -> int:
    """Get the number of pending qualification entries."""
    return len(_qual_batch)


def get_qual_batch_snapshot() -> list[tuple[str, str | None, str]]:
    """Return disqualified entries as (source, skip_reason, date_str) tuples.

    Combines _qual_batch entries with _qual_alert_meta to produce
    the tuples needed for compute_disqual_breakdown().
    """
    if _qual_alert_meta is None:
        return []

    result: list[tuple[str, str | None, str]] = []
    for alert_id, _details_json, _trace_json, skip_reason, _backtest_run_id in _qual_batch:
        meta = _qual_alert_meta.get(alert_id)
        if meta:
            source, date_str = meta
            result.append((source, skip_reason, date_str))
    return result


# =============================================================================
# Mutations
# =============================================================================
def record_alert_meta(alert_id: UUID, source: str, date_str: str) -> None:
    """Record source and date for an alert during backtest batch mode.

    Called from the alert subscriber for every alert processed during backtest,
    so that get_qual_batch_snapshot() can enrich batch entries with source/date.
    """
    if _qual_alert_meta is not None:
        _qual_alert_meta[alert_id] = (source, date_str)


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
