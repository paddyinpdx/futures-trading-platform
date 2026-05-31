"""Unit tests for _stagger_duplicate_trade_alert_timestamps in alerts_backfill.

HTFPVTSWP CSVs can carry multiple alerts at the same H1 bar (multiple
swept pivots simultaneously). The `idx_trade_alerts_backfill_unique`
index keys on (ticker, source, bias, created_at) — without staggering,
the second duplicate aborts the whole batch with a UniqueViolationError.

The stagger function bumps each duplicate's `created_at` by 1µs from the
previous row with the same key so all rows survive as distinct alerts.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from routers.alerts_backfill import _stagger_duplicate_trade_alert_timestamps


def _row(*, ts: datetime, direction: str, price: float, msg: str = "x") -> dict:
    return {
        "created_at": ts,
        "ticker": "MNQ",
        "source": "HTFPVTSWP",
        "direction": direction,
        "price": Decimal(str(price)),
        "tv_alert_message": msg,
    }


def test_two_duplicates_get_microsecond_bump():
    ts = datetime(2023, 1, 5, 7, 0, tzinfo=timezone.utc)
    rows = [
        _row(ts=ts, direction="bullish", price=100.0, msg="a"),
        _row(ts=ts, direction="bullish", price=101.0, msg="b"),
    ]
    _stagger_duplicate_trade_alert_timestamps(rows)
    assert rows[0]["created_at"] == ts
    assert rows[1]["created_at"] == ts + timedelta(microseconds=1)


def test_three_duplicates_bump_one_per_microsecond():
    ts = datetime(2023, 1, 5, 7, 0, tzinfo=timezone.utc)
    rows = [
        _row(ts=ts, direction="bullish", price=100.0),
        _row(ts=ts, direction="bullish", price=101.0),
        _row(ts=ts, direction="bullish", price=102.0),
    ]
    _stagger_duplicate_trade_alert_timestamps(rows)
    assert rows[0]["created_at"] == ts
    assert rows[1]["created_at"] == ts + timedelta(microseconds=1)
    assert rows[2]["created_at"] == ts + timedelta(microseconds=2)


def test_different_bias_does_not_collide():
    # Two rows at the same ts but different `direction` (= different bias)
    # are NOT duplicates under the unique index, so they stay untouched.
    ts = datetime(2023, 1, 6, 11, 0, tzinfo=timezone.utc)
    rows = [
        _row(ts=ts, direction="bullish", price=100.0),
        _row(ts=ts, direction="bearish", price=101.0),
    ]
    _stagger_duplicate_trade_alert_timestamps(rows)
    assert rows[0]["created_at"] == ts
    assert rows[1]["created_at"] == ts


def test_different_ticker_does_not_collide():
    ts = datetime(2023, 1, 6, 11, 0, tzinfo=timezone.utc)
    rows = [
        _row(ts=ts, direction="bullish", price=100.0),
        {**_row(ts=ts, direction="bullish", price=101.0), "ticker": "MES"},
    ]
    _stagger_duplicate_trade_alert_timestamps(rows)
    assert rows[0]["created_at"] == ts
    assert rows[1]["created_at"] == ts


def test_different_source_does_not_collide():
    ts = datetime(2023, 1, 6, 11, 0, tzinfo=timezone.utc)
    rows = [
        _row(ts=ts, direction="bullish", price=100.0),
        {**_row(ts=ts, direction="bullish", price=101.0), "source": "LRCTAG"},
    ]
    _stagger_duplicate_trade_alert_timestamps(rows)
    assert rows[0]["created_at"] == ts
    assert rows[1]["created_at"] == ts


def test_non_overlapping_timestamps_unchanged():
    ts1 = datetime(2023, 1, 5, 7, 0, tzinfo=timezone.utc)
    ts2 = datetime(2023, 1, 5, 8, 0, tzinfo=timezone.utc)
    rows = [
        _row(ts=ts1, direction="bullish", price=100.0),
        _row(ts=ts2, direction="bullish", price=101.0),
    ]
    _stagger_duplicate_trade_alert_timestamps(rows)
    assert rows[0]["created_at"] == ts1
    assert rows[1]["created_at"] == ts2


def test_interleaved_keys_stagger_independently():
    # bullish at 07:00, bearish at 07:00, bullish at 07:00 again.
    # Bullish duplicates bump from each other; bearish in the middle is
    # untouched (different key).
    ts = datetime(2023, 1, 5, 7, 0, tzinfo=timezone.utc)
    rows = [
        _row(ts=ts, direction="bullish", price=100.0),
        _row(ts=ts, direction="bearish", price=101.0),
        _row(ts=ts, direction="bullish", price=102.0),
    ]
    _stagger_duplicate_trade_alert_timestamps(rows)
    assert rows[0]["created_at"] == ts
    assert rows[1]["created_at"] == ts
    assert rows[2]["created_at"] == ts + timedelta(microseconds=1)
