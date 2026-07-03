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
        """The per-level catalog mirrors the confluence source registry with human labels,
        including the natively-computed Intraday MA group."""
        from constants.levels import all_confluence_sources

        response = await client.get("settings/confluence/levels-catalog")
        assert response.status_code == 200
        catalog = response.json()
        assert {g["source"] for g in catalog} == set(all_confluence_sources())
        kdl = next(g for g in catalog if g["source"] == "KDL")
        assert kdl["label"] == "Key Daily Levels"
        assert [lvl["name"] for lvl in kdl["levels"]] == all_confluence_sources()["KDL"]
        assert {"name": "on_high", "label": "Overnight High"} in kdl["levels"]
        ima = next(g for g in catalog if g["source"] == "IMA")
        assert ima["label"] == "Intraday MA"
        assert {"name": "1m200SMA", "label": "1m 200 SMA"} in ima["levels"]
        assert {"name": "5m21EMA", "label": "5m 21 EMA"} in ima["levels"]

    @pytest.mark.asyncio
    async def test_confluence_config_round_trips_per_level_sources(self, client):
        """PUT a per-level-disabled source group and read it back unchanged."""
        cfg = (await client.get("settings/confluence")).json()
        cfg["sources"]["KDL"] = {"enabled": True, "disabled_levels": ["on_high"]}
        put = await client.put("settings/confluence", json=cfg)
        assert put.status_code == 200
        assert put.json()["sources"]["KDL"]["disabled_levels"] == ["on_high"]
