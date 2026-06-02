"""Run-level backtest anomaly checks (services/backtesting/anomaly_detection.py).

Focus: `_check_contract_limits` must not raise a phantom
`max_contracts_exceeded` for a direction-change close-then-open that books the
close and the new open at the SAME simulation timestamp. Regression for the
2026-06-02 false positive ("Peak open contracts: 4, limit RTH=2 at 11:58 PT")
where there were zero overlapping trade intervals — the peak was an artifact of
processing the open before the close at a tied timestamp.
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock
from uuid import uuid4

from services.backtesting.anomaly_detection import _check_contract_limits


def _settings(max_rth: int = 2, max_on: int = 2) -> MagicMock:
    s = MagicMock()
    s.management.max_open_contracts_rth = max_rth
    s.management.max_open_contracts_overnight = max_on
    return s


def _utc(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi, tzinfo=timezone.utc)


def test_genuine_overlap_flags():
    """Two trades truly open at once (4 contracts, limit 2) during RTH → flag."""
    # 18:00 UTC = 10:00 PST (RTH). Both open 18:10-18:40.
    a, b = uuid4(), uuid4()
    trades = [
        {"id": a, "initial_quantity": 2, "opened_at": _utc(2026, 3, 2, 18, 0)},
        {"id": b, "initial_quantity": 2, "opened_at": _utc(2026, 3, 2, 18, 10)},
    ]
    exits = [
        {"closed_at": _utc(2026, 3, 2, 18, 40), "quantity": 2},
        {"closed_at": _utc(2026, 3, 2, 18, 50), "quantity": 2},
    ]
    anomalies = _check_contract_limits(_settings(), trades, exits)
    assert len(anomalies) == 1
    assert anomalies[0].check == "max_contracts_exceeded"


def test_direction_change_close_then_open_no_false_positive():
    """Close-then-open at the SAME timestamp must net to the cap, not exceed it."""
    # A open 17:00 UTC (09:00 PST), closes 19:58 UTC (11:58 PST).
    # B opens 19:58 UTC — the exact instant A closes — closes 20:30 UTC.
    # Never more than 2 contracts actually open at once.
    a, b = uuid4(), uuid4()
    trades = [
        {"id": a, "initial_quantity": 2, "opened_at": _utc(2026, 3, 2, 17, 0)},
        {"id": b, "initial_quantity": 2, "opened_at": _utc(2026, 3, 2, 19, 58)},
    ]
    exits = [
        {"closed_at": _utc(2026, 3, 2, 19, 58), "quantity": 2},  # A close == B open
        {"closed_at": _utc(2026, 3, 2, 20, 30), "quantity": 2},
    ]
    anomalies = _check_contract_limits(_settings(), trades, exits)
    assert anomalies == [], f"phantom contract-limit anomaly: {[a.message for a in anomalies]}"
