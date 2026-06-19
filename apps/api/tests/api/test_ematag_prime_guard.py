"""API tests for the EMATAG backtest prime staleness guard.

POST /backtest must 409 (`ematag_prime_stale`) when a backfill run has EMATAG
enabled but no fresh primed batch — and must NOT fire in live mode, with EMATAG
disabled, or when force_stale_ematag is set. Design: plans/ematag-backtest-prime-guard.md
"""

import pytest

# A fixed PAST window. Must not include today: /trades/open switches to a backtest
# run's trades when one exists for today_pt() (date in [date_range_start, end]), so a
# today-covering run here would poison concurrent live-trade tests. Other backtest
# tests use yesterday/last-week ranges for the same reason. See
# plans/flaky-api-trade-lifecycle-tests.md.
_WINDOW = {"date_range": {"start": "2025-11-03", "end": "2025-11-07"}}
_ENABLE_EMATAG = {"qualification": {"alert_types": {"ematag": {"enabled": True}}}}
_DISABLE_EMATAG = {"qualification": {"alert_types": {"ematag": {"enabled": False}}}}


class TestEmatagPrimeGuard:
    @pytest.mark.asyncio
    async def test_backfill_with_ematag_and_no_prime_returns_409(self, client):
        """No primed batch → 409 with the stale payload + skill hint."""
        response = await client.post(
            "backtest",
            json={**_WINDOW, "alert_origin": "backfill", "settings_override": _ENABLE_EMATAG},
        )
        assert response.status_code == 409
        detail = response.json()["detail"]
        assert detail["error"] == "ematag_prime_stale"
        assert detail["status"] == "missing"
        assert detail["skill_hint"].startswith("/backfill-ematag")
        assert isinstance(detail["causes"], list)

    @pytest.mark.asyncio
    async def test_force_stale_ematag_bypasses_guard(self, client):
        """force_stale_ematag lets the run proceed (no 409)."""
        response = await client.post(
            "backtest",
            json={
                **_WINDOW,
                "alert_origin": "backfill",
                "force_stale_ematag": True,
                "settings_override": _ENABLE_EMATAG,
            },
        )
        assert response.status_code != 409

    @pytest.mark.asyncio
    async def test_live_mode_is_not_guarded(self, client):
        """The guard only applies to backfill mode."""
        response = await client.post(
            "backtest",
            json={**_WINDOW, "alert_origin": "live", "settings_override": _ENABLE_EMATAG},
        )
        assert response.status_code != 409

    @pytest.mark.asyncio
    async def test_ematag_disabled_is_not_guarded(self, client):
        """EMATAG disabled → no guard even in backfill mode."""
        response = await client.post(
            "backtest",
            json={**_WINDOW, "alert_origin": "backfill", "settings_override": _DISABLE_EMATAG},
        )
        assert response.status_code != 409
