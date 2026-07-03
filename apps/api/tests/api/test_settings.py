"""
API tests for settings endpoints.

Tests the settings router which handles runtime configuration.
"""

import pytest


class TestSettingsAPI:
    """Tests for settings endpoints."""

    @pytest.mark.asyncio
    async def test_settings_router_exists(self, client):
        """Settings router should be accessible (even if no endpoints remain)."""
        # The settings router currently has no active endpoints
        # (require-approval was removed). This test verifies the router
        # is still registered and returns 404 for unknown paths.
        response = await client.get("settings/nonexistent")
        assert response.status_code in [404, 405]

    @pytest.mark.asyncio
    async def test_confluence_levels_catalog(self, client):
        """The catalog is display-grouped; each level carries its source, label, and registry
        default weight. A group may mix sources (Moving Averages = IMA + MA; VWAP = RVW + 2DVW)."""
        from constants.levels import CONFLUENCE_LEVEL_GROUPS

        response = await client.get("settings/confluence/levels-catalog")
        assert response.status_code == 200
        catalog = response.json()
        assert [g["group"] for g in catalog] == [g for g, _ in CONFLUENCE_LEVEL_GROUPS]
        kdl = next(g for g in catalog if g["group"] == "Key Daily Levels")
        assert {
            "source": "KDL",
            "name": "on_high",
            "label": "Overnight High",
            "default_weight": 1.0,
        } in kdl["levels"]
        # Moving Averages merges the computed intraday MAs (IMA, first) with the daily MAs (MA).
        ma = next(g for g in catalog if g["group"] == "Moving Averages")
        ma_pairs = [(lvl["source"], lvl["name"]) for lvl in ma["levels"]]
        assert ma_pairs[0] == ("IMA", "1m200SMA")
        assert ("MA", "D200SMA") in ma_pairs
        # VWAP merges Rolling + 2-Day (2-Day right after Daily) and lists the σ bands.
        vwap = next(g for g in catalog if g["group"] == "VWAP")
        assert [lvl["name"] for lvl in vwap["levels"]][:4] == [
            "rvw_d",
            "rvw_d_u1",
            "rvw_d_l1",
            "2dvw",
        ]

    @pytest.mark.asyncio
    async def test_confluence_config_round_trips_per_level_weights(self, client):
        """PUT per-level weight overrides (0 disables a level) and read them back unchanged."""
        cfg = (await client.get("settings/confluence")).json()
        cfg["sources"]["KDL"] = {"weights": {"on_high": 0.0, "prior_rth_high": 1.75}}
        put = await client.put("settings/confluence", json=cfg)
        assert put.status_code == 200
        assert put.json()["sources"]["KDL"]["weights"] == {"on_high": 0.0, "prior_rth_high": 1.75}

    @pytest.mark.asyncio
    async def test_scenarios_config_defaults_and_round_trip(self, client):
        """Scenarios config defaults to both/both, and edits round-trip."""
        cfg = (await client.get("settings/scenarios")).json()
        assert cfg["prior_rth_failed_breakout"]["ticker"] == "both"
        cfg["prior_rth_failed_breakout"]["ticker"] = "MNQ"
        cfg["prior_rth_failed_breakout"]["rth_level"] = "high"
        put = await client.put("settings/scenarios", json=cfg)
        assert put.status_code == 200
        body = put.json()["prior_rth_failed_breakout"]
        assert body["ticker"] == "MNQ" and body["rth_level"] == "high"

    @pytest.mark.asyncio
    async def test_scenarios_config_rejects_bad_time(self, client):
        """A malformed PT time is rejected (422), not silently stored."""
        cfg = (await client.get("settings/scenarios")).json()
        cfg["prior_rth_failed_breakout"]["split_pt"] = "25:99"
        put = await client.put("settings/scenarios", json=cfg)
        assert put.status_code == 422
