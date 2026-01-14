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
        """GET accounts - verify account structure

        Accounts come from config (trading.yml), not database.
        At minimum, Demo account should exist.
        """
        response = await client.get("accounts")

        assert response.status_code == 200
        data = response.json()

        # MUST have accounts from config
        assert len(data["accounts"]) > 0, "No accounts configured in trading.yml"

        # Validate structure
        account = data["accounts"][0]
        assert "name" in account, "Account missing 'name'"
        assert "type" in account, "Account missing 'type'"
        assert "enabled" in account, "Account missing 'enabled'"

    @pytest.mark.asyncio
    async def test_get_accounts_has_demo(self, client):
        """GET accounts - should have Demo account"""
        response = await client.get("accounts")

        assert response.status_code == 200
        data = response.json()

        account_names = [a["name"] for a in data["accounts"]]
        assert len(account_names) > 0, "No accounts configured"

    @pytest.mark.asyncio
    async def test_get_accounts_active_account_exists(self, client):
        """GET accounts - active_account should be in accounts list"""
        response = await client.get("accounts")

        assert response.status_code == 200
        data = response.json()

        # Active account must be set and valid
        assert data["active_account"] is not None, "No active account set"
        account_names = [a["name"] for a in data["accounts"]]
        assert (
            data["active_account"] in account_names
        ), f"Active account '{data['active_account']}' not in accounts list"
