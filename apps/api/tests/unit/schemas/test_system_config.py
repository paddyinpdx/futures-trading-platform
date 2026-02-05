"""
Unit tests for SystemConfig schema.

Tests the Pydantic model that validates system.yml configuration.
"""

from schemas.system_config import AccountConfig, SystemConfig


class TestAccountConfig:
    """Tests for AccountConfig model."""

    def test_default_values(self):
        """Account with just a name should use defaults."""
        account = AccountConfig(name="Test")

        assert account.name == "Test"
        assert account.type == "demo"
        assert account.account_hash is None
        assert account.default_ticker == "SPX"
        assert account.enabled is True

    def test_is_demo_true_for_demo_type(self):
        """Demo type accounts are demo."""
        account = AccountConfig(name="Demo", type="demo")
        assert account.is_demo() is True

    def test_is_demo_true_when_no_hash(self):
        """Accounts without hash are effectively demo."""
        account = AccountConfig(name="Brokerage", type="brokerage", account_hash=None)
        assert account.is_demo() is True

    def test_is_demo_false_with_hash(self):
        """Brokerage accounts with hash are not demo."""
        account = AccountConfig(name="Brokerage", type="brokerage", account_hash="abc123")
        assert account.is_demo() is False

    def test_can_place_orders_requires_hash_and_enabled(self):
        """Can only place orders if not demo, enabled, and has hash."""
        # Demo can't place orders
        assert AccountConfig(name="Demo", type="demo").can_place_orders() is False

        # No hash can't place orders
        assert AccountConfig(name="Brokerage", type="brokerage").can_place_orders() is False

        # Disabled can't place orders
        assert (
            AccountConfig(
                name="Brokerage", type="brokerage", account_hash="abc", enabled=False
            ).can_place_orders()
            is False
        )

        # Has hash, enabled, not demo -> can place orders
        assert (
            AccountConfig(
                name="Brokerage", type="brokerage", account_hash="abc", enabled=True
            ).can_place_orders()
            is True
        )


class TestSystemConfig:
    """Tests for SystemConfig model."""

    def test_default_values(self):
        """Empty config should use all defaults."""
        config = SystemConfig()

        assert config.live_trading is False
        assert config.timezone == "America/Los_Angeles"
        assert config.market_open == "06:30"
        assert config.market_close == "13:00"
        assert config.last_entry_time == "12:30"
        assert config.active_account == "Demo"
        assert config.accounts == []
        assert config.mock_rth_start_time is None

    def test_parses_from_dict(self):
        """Should parse from raw YAML-like dict."""
        raw = {
            "live_trading": True,
            "timezone": "America/New_York",
            "market_open": "09:30",
            "market_close": "16:00",
            "accounts": [
                {"name": "Main", "type": "brokerage", "account_hash": "xyz"},
            ],
            "active_account": "Main",
        }

        config = SystemConfig.model_validate(raw)

        assert config.live_trading is True
        assert config.timezone == "America/New_York"
        assert config.market_open == "09:30"
        assert len(config.accounts) == 1
        assert config.accounts[0].name == "Main"
        assert config.accounts[0].account_hash == "xyz"

    def test_get_account(self):
        """Should retrieve account by name."""
        config = SystemConfig(
            accounts=[
                AccountConfig(name="Demo"),
                AccountConfig(name="Brokerage", type="brokerage"),
            ]
        )

        assert config.get_account("Demo") is not None
        assert config.get_account("Demo").type == "demo"
        assert config.get_account("Brokerage").type == "brokerage"
        assert config.get_account("NonExistent") is None

    def test_get_active_account(self):
        """Should retrieve the active account."""
        config = SystemConfig(
            accounts=[
                AccountConfig(name="Demo"),
                AccountConfig(name="Brokerage", type="brokerage"),
            ],
            active_account="Brokerage",
        )

        active = config.get_active_account()
        assert active is not None
        assert active.name == "Brokerage"

    def test_get_active_account_returns_none_if_not_found(self):
        """Returns None if active account doesn't exist in list."""
        config = SystemConfig(
            accounts=[AccountConfig(name="Demo")],
            active_account="NonExistent",
        )

        assert config.get_active_account() is None
