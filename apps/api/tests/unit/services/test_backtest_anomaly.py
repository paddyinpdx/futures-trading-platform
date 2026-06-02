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


def _exit(**overrides):
    """Build a minimal TradeExitRow dict for testing."""
    now = datetime.now(pytz.UTC)
    base = {
        "id": uuid4(),
        "trade_id": uuid4(),
        "exit_sequence": 1,
        "quantity": 1,
        "exit_price": Decimal("5010.00"),
        "exit_reason": "tp:fallback",
        "pnl_points": Decimal("10.0"),
        "closed_at": now,
        "created_at": now,
    }
    base.update(overrides)
    return base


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
        t = _trade(opened_at=now - timedelta(days=5), closed_at=now)
        result = check_duration(t)
        assert result is not None
        assert result.anomaly_type == AnomalyType.DURATION
        assert "5.0 days" in result.message

    def test_within_max(self):
        # A legit overnight / multi-session hold (< 3 days) is NOT an anomaly.
        now = datetime.now(pytz.UTC)
        t = _trade(opened_at=now - timedelta(hours=30), closed_at=now)
        assert check_duration(t) is None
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

    def test_ignores_remainder_targets(self):
        # Remainder target (qty=0) at 240pts should not count.
        # Only real target at 100pts (pending). Peak of 150 = 1.5x > 1.25x → flags.
        t = _trade(
            peak_pnl_pts=Decimal("150.0"),
            exit_settings={
                "stop_loss": {"price": 4990.0},
                "targets": [
                    {"points": 100.0, "quantity": 2, "level": "fallback", "status": "pending"},
                    {"points": 240.0, "quantity": 0, "level": "remainder"},
                ],
            },
        )
        result = check_peak(t)
        assert result is not None
        assert result.anomaly_type == AnomalyType.PEAK

    def test_remainder_only_no_flag(self):
        # If only remainder targets exist (qty=0), no TP baseline → no flag
        t = _trade(
            peak_pnl_pts=Decimal("300.0"),
            exit_settings={
                "stop_loss": {"price": 4990.0},
                "targets": [{"points": 240.0, "quantity": 0, "level": "remainder"}],
            },
        )
        assert check_peak(t) is None

    def test_all_targets_filled_no_flag(self):
        # All TP targets filled — price running past is expected, not anomalous
        t = _trade(
            peak_pnl_pts=Decimal("200.0"),
            exit_settings={
                "stop_loss": {"price": 4990.0},
                "targets": [
                    {"points": 60.0, "quantity": 2, "level": "val", "status": "filled"},
                    {"points": 100.0, "quantity": 1, "level": "fallback", "status": "filled"},
                    {"points": 200.0, "quantity": 0, "level": "remainder"},
                ],
            },
        )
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
    def test_mismatch_no_exits(self):
        # Long: entry 5000, exit 5010, expected PnL = +10. Actual = -5
        t = _trade(pnl_points=Decimal("-5.0"))
        result = check_pnl_mismatch(t, exits=None)
        assert result is not None
        assert result.anomaly_type == AnomalyType.PNL_MISMATCH

    def test_mismatch_short_no_exits(self):
        t = _trade(
            direction="short",
            entry_price=Decimal("5010.00"),
            exit_price=Decimal("5000.00"),
            pnl_points=Decimal("-5.0"),
        )
        result = check_pnl_mismatch(t, exits=None)
        assert result is not None

    def test_valid_no_exits(self):
        t = _trade()
        assert check_pnl_mismatch(t, exits=None) is None

    def test_blended_from_exits_correct(self):
        # 2 contracts at 65.75pts + 1 contract at 137.75pts
        # Blended = (65.75*2 + 137.75*1) / 3 = 89.75
        t = _trade(initial_quantity=3, pnl_points=Decimal("89.75"))
        exits = [
            _exit(trade_id=t["id"], pnl_points=Decimal("65.75"), quantity=2),
            _exit(trade_id=t["id"], pnl_points=Decimal("137.75"), quantity=1),
        ]
        assert check_pnl_mismatch(t, exits=exits) is None

    def test_blended_from_exits_mismatch(self):
        # Same exits but recorded P&L is way off
        t = _trade(initial_quantity=3, pnl_points=Decimal("50.0"))
        exits = [
            _exit(trade_id=t["id"], pnl_points=Decimal("65.75"), quantity=2),
            _exit(trade_id=t["id"], pnl_points=Decimal("137.75"), quantity=1),
        ]
        result = check_pnl_mismatch(t, exits=exits)
        assert result is not None
        assert result.anomaly_type == AnomalyType.PNL_MISMATCH

    def test_single_exit_matches(self):
        # All 3 contracts closed at once (stop loss)
        t = _trade(
            initial_quantity=3,
            direction="short",
            entry_price=Decimal("5010.00"),
            exit_price=Decimal("5000.00"),
            pnl_points=Decimal("10.0"),
        )
        exits = [
            _exit(trade_id=t["id"], pnl_points=Decimal("10.0"), quantity=3),
        ]
        assert check_pnl_mismatch(t, exits=exits) is None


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
