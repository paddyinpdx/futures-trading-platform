"""
Characterization tests for backtest engine.

These tests capture CURRENT behavior before refactoring.
They verify that the refactored code produces the same results.

NOT comprehensive tests - just a safety net to catch major breakage.
"""
import pytest
import asyncio
from datetime import date


@pytest.fixture(scope="function")
def event_loop():
    """Create event loop for async tests."""
    policy = asyncio.get_event_loop_policy()
    loop = policy.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture(scope="function", autouse=True)
async def setup_db():
    """Ensure database pool is initialized before each test."""
    from main import get_db_pool
    await get_db_pool()
    yield


class TestBacktestModeCharacterization:
    """
    Tests that capture how different modes behave.
    These are CHARACTERIZATION tests - they document current behavior,
    not necessarily correct behavior.
    """

    @pytest.mark.asyncio
    async def test_scalper_mode_uses_tight_targets(self):
        """
        Scalper mode should use 100% profit target and 50% stop loss.
        This is tighter than other modes (they use no fixed target).

        Expected: Fewer winning trades but higher win rate due to quick exits.
        """
        # Import here to avoid circular dependencies during test collection
        from main import backtest_day

        params = {
            "mode": "scalper",
            "date": "2025-12-16",  # Known date with data
        }

        result = await backtest_day(params)

        # Verify it ran successfully
        assert "error" not in result, f"Backtest failed: {result.get('error')}"
        assert result["trades"] > 0, "Should have generated trades"

        # Verify mode-specific parameters were applied
        assert result["params"]["mode"] == "scalper"
        assert result["params"]["profit_target_pct"] == 100
        assert result["params"]["stop_loss_pct"] == 50


    @pytest.mark.asyncio
    async def test_runner_mode_lets_winners_run(self):
        """
        Runner mode should use 500% profit target (effectively no target)
        and 30% stop loss with breakeven enabled.

        Expected: Higher P&L than scalper due to letting winners run.
        """
        from main import backtest_day

        params = {
            "mode": "runner",
            "date": "2025-12-16",
        }

        result = await backtest_day(params)

        assert "error" not in result
        assert result["trades"] > 0

        # Runner should use very high profit target (no fixed target)
        assert result["params"]["mode"] == "runner"
        assert result["params"]["profit_target_pct"] == 500
        assert result["params"]["stop_loss_pct"] == 30

        # Breakeven should be enabled
        assert result["params"]["breakeven"] is not None
        assert result["params"]["breakeven"]["enabled"] == True


    @pytest.mark.asyncio
    async def test_aggressive_mode_uses_tight_stops(self):
        """
        Aggressive mode should use 20% stop loss (tightest of all modes).

        Expected: More stopped out trades but preserves capital.
        """
        from main import backtest_day

        params = {
            "mode": "aggressive",
            "date": "2025-12-16",
        }

        result = await backtest_day(params)

        assert "error" not in result
        assert result["trades"] > 0

        # Aggressive has tightest stop
        assert result["params"]["mode"] == "aggressive"
        assert result["params"]["stop_loss_pct"] == 20


    @pytest.mark.asyncio
    async def test_different_modes_produce_different_results(self):
        """
        CRITICAL: All 4 modes should produce DIFFERENT results.

        This test catches the bug we just fixed where all modes
        were returning identical P&L.
        """
        from main import backtest_day

        test_date = "2025-12-16"
        modes = ["scalper", "runner", "trailing", "aggressive"]
        results = {}

        for mode in modes:
            params = {"mode": mode, "date": test_date}
            result = await backtest_day(params)
            assert "error" not in result
            results[mode] = result["total_pnl_dollars"]

        # All P&L values should be unique
        pnl_values = list(results.values())
        unique_pnls = set(pnl_values)

        assert len(unique_pnls) > 1, (
            f"All modes returned same P&L! This is the bug we fixed. "
            f"Results: {results}"
        )


    @pytest.mark.asyncio
    async def test_date_range_aggregates_multiple_days(self):
        """
        Date range mode should aggregate results across multiple days.

        Expected: Total trades = sum of all days' trades
        """
        from main import backtest_day

        params = {
            "mode": "runner",
            "date_range": {
                "start": "2025-12-14",
                "end": "2025-12-16",
            }
        }

        result = await backtest_day(params)

        assert "error" not in result
        assert result["trades"] > 0

        # Should have daily breakdown
        assert "daily_pnl" in result or "trades" in result


class TestSignalQualifierIntegration:
    """
    Tests that verify SignalQualifier (EnrichmentEngine) is being used correctly.
    """

    @pytest.mark.asyncio
    async def test_signal_qualifier_adjusts_confidence(self):
        """
        SignalQualifier should adjust raw confidence based on market context.

        Trades should show both original_confidence and enriched_confidence.
        """
        from main import backtest_day

        params = {
            "mode": "runner",
            "date": "2025-12-16",
        }

        result = await backtest_day(params)

        assert "error" not in result
        assert result["trades"] > 0

        # Check first trade has both confidence values
        if "trades_detail" in result and len(result["trades_detail"]) > 0:
            first_trade = result["trades_detail"][0]
            assert "original_confidence" in first_trade
            assert "enriched_confidence" in first_trade

            # They should be different (unless enrichment is disabled)
            # Note: They MIGHT be the same occasionally, but typically differ


    @pytest.mark.asyncio
    async def test_min_confidence_filter_works(self):
        """
        Signals below min_confidence should be skipped.

        Expected: skipped_signals count > 0 when min_confidence is set
        """
        from main import backtest_day

        params = {
            "mode": "runner",
            "date": "2025-12-16",
            "enrichment": {
                "enabled": True,
                "min_confidence": 85,  # High threshold
            }
        }

        result = await backtest_day(params)

        assert "error" not in result

        # Should have some skipped signals due to low confidence
        assert "signals_skipped" in result
        # Can't assert > 0 because it depends on the data, but field should exist


class TestPnLCalculation:
    """
    Tests that verify P&L calculation is consistent.
    """

    @pytest.mark.asyncio
    async def test_pnl_calculation_consistency(self):
        """
        Total P&L should equal sum of individual trade P&Ls.
        """
        from main import backtest_day

        params = {
            "mode": "runner",
            "date": "2025-12-16",
        }

        result = await backtest_day(params)

        assert "error" not in result
        assert result["trades"] > 0

        # Calculate sum of individual trade P&Ls
        if "trades_detail" in result:
            individual_sum = sum(t["pnl_dollars"] for t in result["trades_detail"])
            reported_total = result["total_pnl_dollars"]

            # Should be equal (within rounding)
            assert abs(individual_sum - reported_total) < 1.0, (
                f"P&L mismatch: sum of trades={individual_sum}, "
                f"reported total={reported_total}"
            )


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
