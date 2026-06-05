"""Unit tests for the dropped-CommissionReport detector.

The detector's job is to make a silent failure loud: when IBKR drops a
closing fill's CommissionReport, that fill's commission/realized stay NULL
and the broker-truth P&L is understated. The repo query encodes the
fingerprint — a closing fill with no commission, catching both full and
partial dropouts (covered end-to-end by
test_trade_mgmt_suite.TestDroppedCommissionReport). These tests pin the
service orchestration — that each suspect is alerted exactly once per process
lifetime and that a push failure can't kill the loop.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest


def _suspect(points: float = 102.0, ticker: str = "MNQ") -> dict:
    return {
        "id": uuid4(),
        "ticker": ticker,
        "direction": "long",
        "pnl_points": points,
        "closed_at": None,
        "fill_count": 4,
    }


def _detector(suspects: list[dict]):
    from services.missing_broker_pnl_detector import MissingBrokerPnlDetector

    repo = MagicMock()
    repo.find_closed_trades_missing_broker_pnl = AsyncMock(return_value=suspects)
    return MissingBrokerPnlDetector(repo), repo


@pytest.mark.asyncio
async def test_alerts_each_suspect_once():
    suspects = [_suspect(), _suspect()]
    detector, _ = _detector(suspects)

    with patch("services.missing_broker_pnl_detector.send_push", new=AsyncMock()) as push:
        fresh = await detector.run_once()
        assert len(fresh) == 2
        assert push.await_count == 2

        # Same suspects on the next pass → already alerted → no re-push.
        again = await detector.run_once()
        assert again == []
        assert push.await_count == 2


@pytest.mark.asyncio
async def test_new_suspect_after_first_pass_is_alerted():
    first = _suspect()
    detector, repo = _detector([first])

    with patch("services.missing_broker_pnl_detector.send_push", new=AsyncMock()) as push:
        await detector.run_once()
        assert push.await_count == 1

        second = _suspect()
        repo.find_closed_trades_missing_broker_pnl.return_value = [first, second]
        fresh = await detector.run_once()
        assert [s["id"] for s in fresh] == [second["id"]]
        assert push.await_count == 2


@pytest.mark.asyncio
async def test_push_failure_does_not_propagate():
    detector, _ = _detector([_suspect()])

    with patch(
        "services.missing_broker_pnl_detector.send_push",
        new=AsyncMock(side_effect=RuntimeError("pushover down")),
    ):
        # _alert swallows the push error; run_once completes and the suspect
        # is still marked alerted (we don't retry a transient push forever).
        fresh = await detector.run_once()
        assert len(fresh) == 1
        assert await detector.run_once() == []


@pytest.mark.asyncio
async def test_run_once_passes_thresholds_to_repo():
    detector, repo = _detector([])

    await detector.run_once(grace_minutes=20, lookback_hours=12, min_abs_points=5.0)

    repo.find_closed_trades_missing_broker_pnl.assert_awaited_once_with(
        grace_minutes=20, lookback_hours=12, min_abs_points=5.0
    )
