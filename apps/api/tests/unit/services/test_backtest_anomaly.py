"""Unit tests for backtest trade anomaly detection."""

from datetime import datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytz

from services.backtest_anomaly import (
    AnomalyType,
    check_drawdown,
    check_duration,
    check_duplicates,
    check_peak,
    check_pnl_mismatch,
    check_timestamp,
    detect_anomalies,
)


def _trade(**overrides):
    """Build a minimal TradeRowWithContext dict for testing."""
    now = datetime.now(pytz.UTC)
    base = {
        "id": uuid4(),
        "opened_at": now - timedelta(hours=2),
        "closed_at": now,
        "entry_price": Decimal("5000.00"),
        "exit_price": Decimal("5010.00"),
        "direction": "long",
        "pnl_points": Decimal("10.00"),
        "max_drawdown_pts": Decimal("5.0"),
        "peak_pnl_pts": Decimal("12.0"),
        "initial_quantity": 3,
        "remaining_quantity": 0,
        "status": "closed",
        "ticker": "MNQ",
        "exit_settings": {
            "stop_loss": {"price": 4990.0},
            "targets": [
                {"points": 10.0, "quantity": 2, "level": "fallback"},
                {"points": 15.0, "quantity": 1, "level": "fallback"},
            ],
        },
        "trade_alert_qualification_id": uuid4(),
    }
    base.update(overrides)
    return base


class TestCheckTimestamp:
    def test_violation(self):
        now = datetime.now(pytz.UTC)
        t = _trade(opened_at=now, closed_at=now - timedelta(hours=5))
        result = check_timestamp(t)
        assert result is not None
        assert result.anomaly_type == AnomalyType.TIMESTAMP

    def test_valid(self):
        assert check_timestamp(_trade()) is None


class TestCheckDuration:
    def test_exceeds_max(self):
        now = datetime.now(pytz.UTC)
        t = _trade(opened_at=now - timedelta(hours=30), closed_at=now)
        result = check_duration(t)
        assert result is not None
        assert result.anomaly_type == AnomalyType.DURATION
        assert "30.0h" in result.message

    def test_within_max(self):
        assert check_duration(_trade()) is None


class TestCheckDrawdown:
    def test_exceeds_threshold(self):
        # Stop at 4990, entry at 5000 = 10pt distance. DD of 15 = 1.5x > 1.25x
        t = _trade(max_drawdown_pts=Decimal("15.0"))
        result = check_drawdown(t)
        assert result is not None
        assert result.anomaly_type == AnomalyType.DRAWDOWN

    def test_within_threshold(self):
        # DD of 12 = 1.2x < 1.25x
        t = _trade(max_drawdown_pts=Decimal("12.0"))
        assert check_drawdown(t) is None

    def test_exactly_at_threshold(self):
        # DD of 12.5 = exactly 1.25x — should NOT flag (> not >=)
        t = _trade(max_drawdown_pts=Decimal("12.5"))
        assert check_drawdown(t) is None

    def test_no_stop(self):
        t = _trade(exit_settings={"targets": []})
        assert check_drawdown(t) is None


class TestCheckPeak:
    def test_exceeds_threshold(self):
        # Largest TP is 15pts. Peak of 20 = 1.33x > 1.25x
        t = _trade(peak_pnl_pts=Decimal("20.0"))
        result = check_peak(t)
        assert result is not None
        assert result.anomaly_type == AnomalyType.PEAK

    def test_within_threshold(self):
        # Peak of 12 vs largest TP of 15 = 0.8x
        t = _trade(peak_pnl_pts=Decimal("12.0"))
        assert check_peak(t) is None

    def test_no_targets(self):
        t = _trade(exit_settings={"stop_loss": {"price": 4990.0}, "targets": []})
        assert check_peak(t) is None


class TestCheckDuplicates:
    def test_finds_duplicates(self):
        qual_id = uuid4()
        t1 = _trade(trade_alert_qualification_id=qual_id, entry_price=Decimal("5000.00"))
        t2 = _trade(trade_alert_qualification_id=qual_id, entry_price=Decimal("5000.00"))
        results = check_duplicates([t1, t2])
        assert len(results) == 2
        assert all(r.anomaly_type == AnomalyType.DUPLICATE for r in results)

    def test_no_duplicates(self):
        t1 = _trade()
        t2 = _trade()
        assert check_duplicates([t1, t2]) == []

    def test_different_entry_not_duplicate(self):
        qual_id = uuid4()
        t1 = _trade(trade_alert_qualification_id=qual_id, entry_price=Decimal("5000.00"))
        t2 = _trade(trade_alert_qualification_id=qual_id, entry_price=Decimal("5010.00"))
        assert check_duplicates([t1, t2]) == []


class TestCheckPnlMismatch:
    def test_mismatch_long(self):
        # Long: entry 5000, exit 5010, expected PnL = +10. Actual = -5
        t = _trade(pnl_points=Decimal("-5.0"))
        result = check_pnl_mismatch(t)
        assert result is not None
        assert result.anomaly_type == AnomalyType.PNL_MISMATCH

    def test_mismatch_short(self):
        # Short: entry 5010, exit 5000, expected PnL = +10. Actual = -5
        t = _trade(
            direction="short",
            entry_price=Decimal("5010.00"),
            exit_price=Decimal("5000.00"),
            pnl_points=Decimal("-5.0"),
        )
        result = check_pnl_mismatch(t)
        assert result is not None

    def test_valid_long(self):
        assert check_pnl_mismatch(_trade()) is None

    def test_valid_short(self):
        t = _trade(
            direction="short",
            entry_price=Decimal("5010.00"),
            exit_price=Decimal("5000.00"),
            pnl_points=Decimal("10.0"),
        )
        assert check_pnl_mismatch(t) is None

    def test_skips_partial_close(self):
        # remaining_quantity != 0 and != initial_quantity = partial close
        t = _trade(initial_quantity=3, remaining_quantity=1, pnl_points=Decimal("-50.0"))
        assert check_pnl_mismatch(t) is None


class TestDetectAnomalies:
    def test_clean_trades(self):
        trades = [_trade() for _ in range(5)]
        report = detect_anomalies(trades)
        assert report.total_count == 0
        assert len(report.flagged_trade_ids) == 0

    def test_mixed_anomalies(self):
        now = datetime.now(pytz.UTC)
        trades = [
            _trade(),  # clean
            _trade(opened_at=now, closed_at=now - timedelta(hours=1)),  # timestamp
            _trade(max_drawdown_pts=Decimal("15.0")),  # drawdown
        ]
        report = detect_anomalies(trades)
        assert report.total_count == 2
        assert len(report.flagged_trade_ids) == 2

    def test_multiple_anomalies_same_trade(self):
        now = datetime.now(pytz.UTC)
        t = _trade(
            opened_at=now,
            closed_at=now - timedelta(hours=1),
            max_drawdown_pts=Decimal("15.0"),
        )
        report = detect_anomalies([t])
        assert report.total_count == 2
        assert len(report.flagged_trade_ids) == 1
        assert len(report.anomalies_by_trade[t["id"]]) == 2
