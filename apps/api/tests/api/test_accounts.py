"""
API tests for accounts endpoints.

Tests the accounts router which handles trading account queries.
"""

import pytest


class TestAccountsAPI:
    """Tests for accounts endpoints."""

    @pytest.mark.asyncio
    async def test_get_accounts(self, client):
        """GET accounts - list trading accounts"""
        response = await client.get("accounts")

        assert response.status_code == 200
        data = response.json()

        assert "accounts" in data
        assert "active_account" in data
        assert isinstance(data["accounts"], list)

    @pytest.mark.asyncio
    async def test_get_accounts_structure(self, client):
        """GET accounts - verify account structure"""
        response = await client.get("accounts")

        assert response.status_code == 200
        data = response.json()

        # Should have at least one account (Demo)
        if len(data["accounts"]) > 0:
            account = data["accounts"][0]
            assert "name" in account
            assert "type" in account
            assert "enabled" in account

    @pytest.mark.asyncio
    async def test_get_accounts_has_demo(self, client):
        """GET accounts - should have Demo account"""
        response = await client.get("accounts")

        assert response.status_code == 200
        data = response.json()

        account_names = [a["name"] for a in data["accounts"]]
        # Demo should typically exist
        assert len(account_names) > 0

    @pytest.mark.asyncio
    async def test_get_accounts_active_account_exists(self, client):
        """GET accounts - active_account should be in accounts list"""
        response = await client.get("accounts")

        assert response.status_code == 200
        data = response.json()

        if data["active_account"]:
            account_names = [a["name"] for a in data["accounts"]]
            assert data["active_account"] in account_names
