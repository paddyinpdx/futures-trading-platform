"""
Unit tests for equity computation functions in utils/stats.py.

Tests simulate realistic trading scenarios with MES futures ($5/pt multiplier)
to verify equity tracking produces correct peak P&L and drawdown values.
"""

from datetime import datetime, timezone
from decimal import Decimal

from utils.stats import (
    compute_aggregate_equity_metrics,
    compute_equity_snapshot,
    derive_equity_metrics,
)


class TestComputeEquitySnapshot:
    """Tests for compute_equity_snapshot()."""

    def test_no_trades_returns_realized_pnl(self):
        result = compute_equity_snapshot([], 100.0, 5900.0, 5)
        assert result == 100.0

    def test_single_long_trade_unrealized_profit(self):
        trades = [
            {
                "entry_price": Decimal("5900.00"),
                "direction": "long",
                "remaining_quantity": 1,
                "id": "abc",
                "status": "open",
            }
        ]
        # Price at 5910 = +10 pts * 5 multiplier = +50
        result = compute_equity_snapshot(trades, 0.0, 5910.0, 5)
        assert result == 50.0

    def test_single_short_trade_unrealized_profit(self):
        trades = [
            {
                "entry_price": Decimal("5900.00"),
                "direction": "short",
                "remaining_quantity": 1,
                "id": "abc",
                "status": "open",
            }
        ]
        # Price at 5890 = +10 pts * 5 multiplier = +50
        result = compute_equity_snapshot(trades, 0.0, 5890.0, 5)
        assert result == 50.0

    def test_long_trade_unrealized_loss(self):
        trades = [
            {
                "entry_price": Decimal("5900.00"),
                "direction": "long",
                "remaining_quantity": 2,
                "id": "abc",
                "status": "open",
            }
        ]
        # Price at 5895 = -5 pts * 2 qty * 5 multiplier = -50
        result = compute_equity_snapshot(trades, 0.0, 5895.0, 5)
        assert result == -50.0

    def test_realized_plus_unrealized(self):
        trades = [
            {
                "entry_price": Decimal("5900.00"),
                "direction": "long",
                "remaining_quantity": 1,
                "id": "abc",
                "status": "open",
            }
        ]
        # Realized 75 from closed trades + unrealized +25 from open
        result = compute_equity_snapshot(trades, 75.0, 5905.0, 5)
        assert result == 100.0

    def test_multiple_trades(self):
        trades = [
            {
                "entry_price": Decimal("5900.00"),
                "direction": "long",
                "remaining_quantity": 1,
                "id": "a",
                "status": "open",
            },
            {
                "entry_price": Decimal("5910.00"),
                "direction": "short",
                "remaining_quantity": 1,
                "id": "b",
                "status": "open",
            },
        ]
        # Long: 5920 - 5900 = +20 pts * 5 = +100
        # Short: 5910 - 5920 = -10 pts * 5 = -50
        # Total unrealized = +50
        result = compute_equity_snapshot(trades, 0.0, 5920.0, 5)
        assert result == 50.0

    def test_uses_initial_quantity_fallback(self):
        trades = [
            {
                "entry_price": Decimal("5900.00"),
                "direction": "long",
                "initial_quantity": 3,
                "id": "abc",
                "status": "open",
            }
        ]
        # No remaining_quantity, should use initial_quantity
        result = compute_equity_snapshot(trades, 0.0, 5910.0, 5)
        assert result == 150.0  # 10 pts * 3 qty * 5 mult

    def test_defaults_to_quantity_1(self):
        trades = [
            {
                "entry_price": Decimal("5900.00"),
                "direction": "long",
                "id": "abc",
                "status": "open",
            }
        ]
        # No quantity fields at all, should default to 1
        result = compute_equity_snapshot(trades, 0.0, 5910.0, 5)
        assert result == 50.0  # 10 pts * 1 qty * 5 mult


class TestDeriveEquityMetrics:
    """Tests for derive_equity_metrics()."""

    def test_empty_curve(self):
        result = derive_equity_metrics([])
        assert result["max_profit"] == 0.0
        assert result["max_drawdown"] == 0.0
        assert result["final_pnl"] == 0.0
        assert result["max_profit_ts"] is None
        assert result["max_drawdown_ts"] is None

    def test_single_point(self):
        result = derive_equity_metrics([[1000.0, 50.0]])
        assert result["max_profit"] == 50.0
        assert result["max_profit_ts"] == 1000.0
        assert result["max_drawdown"] == 0.0  # No drawdown from a single point
        assert result["final_pnl"] == 50.0

    def test_monotonic_increase(self):
        curve = [[1000.0, 10.0], [2000.0, 30.0], [3000.0, 50.0]]
        result = derive_equity_metrics(curve)
        assert result["max_profit"] == 50.0
        assert result["max_profit_ts"] == 3000.0
        assert result["max_drawdown"] == 0.0  # No drawdown
        assert result["final_pnl"] == 50.0

    def test_drawdown_from_peak(self):
        curve = [
            [1000.0, 100.0],  # Peak
            [2000.0, 60.0],  # Drawdown of -40
            [3000.0, 80.0],  # Recovery
        ]
        result = derive_equity_metrics(curve)
        assert result["max_profit"] == 100.0
        assert result["max_profit_ts"] == 1000.0
        assert result["max_drawdown"] == -40.0
        assert result["max_drawdown_ts"] == 2000.0
        assert result["final_pnl"] == 80.0

    def test_deeper_second_drawdown(self):
        curve = [
            [1000.0, 50.0],
            [2000.0, 100.0],  # First peak
            [3000.0, 70.0],  # DD -30 from 100
            [4000.0, 120.0],  # New peak
            [5000.0, 60.0],  # DD -60 from 120 (deeper)
        ]
        result = derive_equity_metrics(curve)
        assert result["max_profit"] == 120.0
        assert result["max_profit_ts"] == 4000.0
        assert result["max_drawdown"] == -60.0
        assert result["max_drawdown_ts"] == 5000.0
        assert result["final_pnl"] == 60.0

    def test_all_negative(self):
        curve = [
            [1000.0, -10.0],
            [2000.0, -30.0],
            [3000.0, -20.0],
        ]
        result = derive_equity_metrics(curve)
        assert result["max_profit"] == 0.0  # Never went positive
        assert result["max_drawdown"] == -30.0
        assert result["final_pnl"] == -20.0

    def test_starts_at_zero(self):
        curve = [
            [1000.0, 0.0],
            [2000.0, 25.0],
            [3000.0, -10.0],  # Peak-to-trough: 25 → -10 = -35
            [4000.0, 50.0],
        ]
        result = derive_equity_metrics(curve)
        assert result["max_profit"] == 50.0
        assert result["max_drawdown"] == -35.0  # From peak of 25 to trough of -10
        assert result["max_drawdown_ts"] == 3000.0
        assert result["final_pnl"] == 50.0


class TestRealisticTradingScenarios:
    """End-to-end scenarios simulating realistic backtest equity tracking.

    These tests verify the full flow: open trades → price moves → close trades,
    computing equity snapshots at each step — as the backtest event loop does.

    All scenarios use MES futures: $5/pt multiplier, 5 contracts.
    """

    MULTIPLIER = 5

    def _make_trade(
        self,
        trade_id: str,
        direction: str,
        entry_price: float,
        qty: int = 5,
        status: str = "open",
        pnl_dollars: float = 0.0,
        opened_at: datetime | None = None,
    ) -> dict:
        return {
            "id": trade_id,
            "direction": direction,
            "entry_price": Decimal(str(entry_price)),
            "remaining_quantity": qty,
            "initial_quantity": qty,
            "status": status,
            "pnl_dollars": Decimal(str(pnl_dollars)),
            "backtest_run_id": "run-1",
            "opened_at": opened_at or datetime(2026, 1, 29, 14, 0, tzinfo=timezone.utc),
        }

    def test_single_winning_trade_day(self):
        """Short trade enters at 7004.50, price drops to 6997.50 (+7 pts), closed EOD.

        Peak = +7 pts * 5 qty * $5 = $175
        Final = $175 (closed at best point)
        """
        trade = self._make_trade("t1", "short", 7004.50)
        curve: list[list[float]] = []

        # T1: Trade opens, price at entry — equity = 0
        equity = compute_equity_snapshot([trade], 0.0, 7004.50, self.MULTIPLIER)
        assert equity == 0.0
        curve.append([1000.0, equity])

        # T2: Price drops to 7000 — unrealized +4.5 pts * 5 * $5 = $112.50
        equity = compute_equity_snapshot([trade], 0.0, 7000.0, self.MULTIPLIER)
        assert equity == 112.50
        curve.append([2000.0, equity])

        # T3: Price drops to 6997.50 — unrealized +7 pts * 5 * $5 = $175
        equity = compute_equity_snapshot([trade], 0.0, 6997.50, self.MULTIPLIER)
        assert equity == 175.0
        curve.append([3000.0, equity])

        # T4: EOD close — trade closed at 6997.50 with pnl_dollars = 175
        trade["status"] = "closed"
        trade["pnl_dollars"] = Decimal("175")
        equity = compute_equity_snapshot([], 175.0, 6997.50, self.MULTIPLIER)
        assert equity == 175.0
        curve.append([4000.0, equity])

        metrics = derive_equity_metrics(curve)
        assert metrics["max_profit"] == 175.0
        assert metrics["max_drawdown"] == 0.0  # Never went negative
        assert metrics["final_pnl"] == 175.0

    def test_losing_day_three_short_trades(self):
        """Three shorts on a day when price rises. Simulates the Jan 29 scenario.

        Trade 1: short @ 7004.50, exit @ 6997.50 → +$175 (winner)
        Trade 2: short @ 6982.00, exit @ 6997.50 → -$387.50 (loser)
        Trade 3: short @ 6987.25, exit @ 6997.50 → -$256.25 (loser)
        Total: -$468.75
        """
        t1 = self._make_trade("t1", "short", 7004.50)
        t2 = self._make_trade("t2", "short", 6982.00)
        t3 = self._make_trade("t3", "short", 6987.25)

        curve: list[list[float]] = []

        # T1: Only t1 open, price at 7000 → +4.5 * 5 * 5 = +112.50
        equity = compute_equity_snapshot([t1], 0.0, 7000.0, self.MULTIPLIER)
        assert equity == 112.50
        curve.append([1000.0, equity])

        # T2: t1 still open, price drops to 6997 → +7.5 * 5 * 5 = +187.50
        equity = compute_equity_snapshot([t1], 0.0, 6997.0, self.MULTIPLIER)
        assert equity == 187.50
        curve.append([2000.0, equity])

        # T3: t2 opens, price at 6985 → t1 unrealized: +19.5*25=487.50, t2: -3*25=-75
        equity = compute_equity_snapshot([t1, t2], 0.0, 6985.0, self.MULTIPLIER)
        assert equity == 412.50  # 487.50 - 75
        curve.append([3000.0, equity])

        # T4: t3 opens, price rises to 6997.50 — all 3 open
        # t1: (7004.50-6997.50)*5*5 = +175, t2: (6982-6997.50)*5*5 = -387.50
        # t3: (6987.25-6997.50)*5*5 = -256.25, total = -468.75
        equity = compute_equity_snapshot([t1, t2, t3], 0.0, 6997.50, self.MULTIPLIER)
        assert equity == -468.75
        curve.append([4000.0, equity])

        # T5: EOD close — all closed at 6997.50
        t1["status"] = "closed"
        t1["pnl_dollars"] = Decimal("175")
        t2["status"] = "closed"
        t2["pnl_dollars"] = Decimal("-387.50")
        t3["status"] = "closed"
        t3["pnl_dollars"] = Decimal("-256.25")
        realized = 175 + (-387.50) + (-256.25)
        equity = compute_equity_snapshot([], realized, 6997.50, self.MULTIPLIER)
        assert equity == -468.75
        curve.append([5000.0, equity])

        metrics = derive_equity_metrics(curve)
        # Peak was at T3 when only t1 and t2 open and price favored t1
        assert metrics["max_profit"] == 412.50
        assert metrics["final_pnl"] == -468.75
        # Max drawdown from peak of 412.50 to trough of -468.75
        assert metrics["max_drawdown"] == -881.25

    def test_day_isolation_only_current_day_trades(self):
        """Verify that equity snapshot only includes trades from the current day.

        This tests the invariant that the backtest event loop must enforce:
        in a multi-day run, only trades opened on the current day should be
        included in the equity snapshot.

        Bug scenario (pre-fix): if day 1 had $4000 realized P&L, day 2's
        equity curve would start at $4000 instead of $0.
        """
        # Simulate what the backtest loop SHOULD pass: only current-day trades
        day2_trade = self._make_trade("d2-t1", "long", 5900.0, status="open")

        # Day 2 snapshot should NOT include day 1's realized P&L
        # The backtest loop filters by opened_at before calling compute_equity_snapshot
        equity = compute_equity_snapshot([day2_trade], 0.0, 5910.0, self.MULTIPLIER)
        assert equity == 250.0  # Only this trade's unrealized: 10 * 5 * 5

        # Wrong: if day 1's $4000 realized leaked in
        equity_wrong = compute_equity_snapshot([day2_trade], 4000.0, 5910.0, self.MULTIPLIER)
        assert equity_wrong == 4250.0  # This would be the bug

    def test_partial_exits_realized_pnl(self):
        """Scale-out trade: 5 contracts, exit 3 at target, 2 remain open."""
        trade = self._make_trade("t1", "long", 5900.0, qty=2)  # 2 remaining after exit

        # 3 contracts exited at 5910 → realized = 10 * 3 * 5 = $150
        partial_realized = 150.0

        # 2 contracts still open, price at 5908
        equity = compute_equity_snapshot([trade], partial_realized, 5908.0, self.MULTIPLIER)
        # Unrealized: (5908 - 5900) * 2 * 5 = $80
        assert equity == 230.0  # 150 + 80


class TestComputeAggregateEquityMetrics:
    """Tests for compute_aggregate_equity_metrics().

    Verifies that multi-day equity metrics are computed by chaining daily
    curves with cumulative offset, NOT by taking max/min across days.

    The original bug: each day's curve starts from $0. Taking
    max(per-day peak) across days would report Peak $6,956 even when
    total P&L is $11,544 — an impossibility (peak must be >= final P&L).
    """

    def test_peak_gte_final_pnl_two_winning_days(self):
        """Two winning days: cumulative peak must be >= total P&L.

        Day 1: peaks at $6,956, ends at $4,000
        Day 2: peaks at $8,000, ends at $7,544

        Old (wrong) logic: max($6,956, $8,000) = $8,000
        Correct logic: Day 2 curve offset by Day 1 final ($4,000),
            so Day 2 peak = $8,000 + $4,000 = $12,000
        Final P&L = $4,000 + $7,544 = $11,544
        Peak must be $12,000 (>= $11,544) ✓
        """
        daily_metrics = {
            "2026-01-27": {
                "curve": [
                    [1000.0, 0.0],
                    [2000.0, 6956.0],  # Intraday peak
                    [3000.0, 4000.0],  # EOD
                ],
                "final_pnl": 4000.0,
            },
            "2026-01-28": {
                "curve": [
                    [4000.0, 0.0],
                    [5000.0, 8000.0],  # Intraday peak
                    [6000.0, 7544.0],  # EOD
                ],
                "final_pnl": 7544.0,
            },
        }
        result = compute_aggregate_equity_metrics(daily_metrics)

        # Cumulative final P&L
        assert result["final_pnl"] == 11544.0

        # Cumulative peak: Day 2 peak ($8,000) + Day 1 offset ($4,000) = $12,000
        assert result["max_profit"] == 12000.0

        # Peak must always be >= final P&L (the original bug)
        assert result["max_profit"] >= result["final_pnl"]

    def test_peak_from_day1_when_day2_negative(self):
        """Day 1 profitable, Day 2 loses money.

        Day 1: peaks at $5,000, ends at $3,000
        Day 2: peaks at $1,000, ends at -$500

        Cumulative peak: max($5,000, $1,000+$3,000) = $5,000 (from Day 1)
        Final = $3,000 + (-$500) = $2,500
        """
        daily_metrics = {
            "2026-01-27": {
                "curve": [
                    [1000.0, 0.0],
                    [2000.0, 5000.0],
                    [3000.0, 3000.0],
                ],
                "final_pnl": 3000.0,
            },
            "2026-01-28": {
                "curve": [
                    [4000.0, 0.0],
                    [5000.0, 1000.0],
                    [6000.0, -500.0],
                ],
                "final_pnl": -500.0,
            },
        }
        result = compute_aggregate_equity_metrics(daily_metrics)

        assert result["final_pnl"] == 2500.0
        assert result["max_profit"] == 5000.0
        assert result["max_profit"] >= result["final_pnl"]

    def test_drawdown_spans_day_boundary(self):
        """Drawdown that crosses from Day 1 into Day 2.

        Day 1: peaks at $2,000, ends at $500
        Day 2: drops to -$1,000, recovers to $200

        Cumulative: peak = $2,000
        Trough = $500 (offset) + (-$1,000) = -$500
        Drawdown = -$500 - $2,000 = -$2,500
        """
        daily_metrics = {
            "2026-01-27": {
                "curve": [
                    [1000.0, 0.0],
                    [2000.0, 2000.0],
                    [3000.0, 500.0],
                ],
                "final_pnl": 500.0,
            },
            "2026-01-28": {
                "curve": [
                    [4000.0, 0.0],
                    [5000.0, -1000.0],  # Trough
                    [6000.0, 200.0],
                ],
                "final_pnl": 200.0,
            },
        }
        result = compute_aggregate_equity_metrics(daily_metrics)

        assert result["final_pnl"] == 700.0
        # Cumulative trough: -1000 + 500 offset = -500
        # Drawdown from peak 2000: -500 - 2000 = -2500
        assert result["max_drawdown"] == -2500.0

    def test_three_days_cumulative_offset(self):
        """Three days to verify offset accumulates correctly.

        Day 1: ends at $1,000
        Day 2: ends at $2,000
        Day 3: peaks at $500

        Day 3 peak cumulative = $500 + $1,000 + $2,000 = $3,500
        """
        daily_metrics = {
            "2026-01-27": {
                "curve": [[1000.0, 0.0], [2000.0, 1000.0]],
                "final_pnl": 1000.0,
            },
            "2026-01-28": {
                "curve": [[3000.0, 0.0], [4000.0, 2000.0]],
                "final_pnl": 2000.0,
            },
            "2026-01-29": {
                "curve": [[5000.0, 0.0], [6000.0, 500.0]],
                "final_pnl": 500.0,
            },
        }
        result = compute_aggregate_equity_metrics(daily_metrics)

        assert result["final_pnl"] == 3500.0
        assert result["max_profit"] == 3500.0

    def test_single_day_returns_same_as_derive(self):
        """Single day: aggregate should match derive_equity_metrics exactly."""
        curve = [[1000.0, 0.0], [2000.0, 100.0], [3000.0, 50.0]]
        daily_metrics = {
            "2026-01-27": {
                "curve": curve,
                "final_pnl": 50.0,
            },
        }
        result = compute_aggregate_equity_metrics(daily_metrics)
        expected = derive_equity_metrics(curve)

        assert result["max_profit"] == expected["max_profit"]
        assert result["max_drawdown"] == expected["max_drawdown"]
        assert result["final_pnl"] == expected["final_pnl"]

    def test_empty_metrics(self):
        """No daily metrics returns zeros."""
        result = compute_aggregate_equity_metrics({})
        assert result["max_profit"] == 0.0
        assert result["max_drawdown"] == 0.0
        assert result["final_pnl"] == 0.0

    def test_skips_underscore_keys(self):
        """Keys starting with '_' (like '_aggregate') are excluded."""
        daily_metrics = {
            "2026-01-27": {
                "curve": [[1000.0, 0.0], [2000.0, 100.0]],
                "final_pnl": 100.0,
            },
            "_aggregate": {
                "max_profit": 999.0,  # Should be ignored
                "curve": [[9000.0, 999.0]],
                "final_pnl": 999.0,
            },
        }
        result = compute_aggregate_equity_metrics(daily_metrics)
        assert result["max_profit"] == 100.0
        assert result["final_pnl"] == 100.0

    def test_day_without_curve_skipped(self):
        """Days with no curve data are skipped but their final_pnl still offsets."""
        daily_metrics = {
            "2026-01-27": {
                "curve": [[1000.0, 0.0], [2000.0, 500.0]],
                "final_pnl": 500.0,
            },
            "2026-01-28": {
                "final_pnl": 200.0,
                # No curve — day had no price events (no trades opened)
            },
            "2026-01-29": {
                "curve": [[5000.0, 0.0], [6000.0, 300.0]],
                "final_pnl": 300.0,
            },
        }
        result = compute_aggregate_equity_metrics(daily_metrics)

        # Day 2 has no curve but its final_pnl still adds to offset
        # Day 3 offset = 500 + 200 = 700; Day 3 peak = 300 + 700 = 1000
        assert result["final_pnl"] == 1000.0
        assert result["max_profit"] == 1000.0
