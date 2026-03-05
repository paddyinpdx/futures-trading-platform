"""
Unit tests for SystemConfig schema.

Tests the Pydantic model that validates system-wide configuration.
"""

from schemas.system_config import SystemConfig


class TestSystemConfig:
    """Tests for SystemConfig model."""

    def test_default_values(self):
        """Empty config should use all defaults."""
        config = SystemConfig()

        assert config.timezone == "America/Los_Angeles"
        assert config.market_open == "06:30"
        assert config.market_close == "13:00"
        assert config.enabled is True
        assert config.live_trading is False
        assert config.announce_trades is True
        assert config.announce_report is True
        assert config.require_approval_always is False
        assert config.mock_rth_start_time is None

    def test_parses_from_dict(self):
        """Should parse from raw dict (e.g. from DB row)."""
        raw = {
            "timezone": "America/New_York",
            "market_open": "09:30",
            "market_close": "16:00",
            "enabled": False,
            "live_trading": True,
            "announce_trades": False,
            "announce_report": False,
            "require_approval_always": True,
            "mock_rth_start_time": "07:00",
        }

        config = SystemConfig.model_validate(raw)

        assert config.timezone == "America/New_York"
        assert config.market_open == "09:30"
        assert config.market_close == "16:00"
        assert config.enabled is False
        assert config.live_trading is True
        assert config.announce_trades is False
        assert config.announce_report is False
        assert config.require_approval_always is True
        assert config.mock_rth_start_time == "07:00"

    def test_partial_dict_uses_defaults(self):
        """Partial dict should fill in defaults for missing fields."""
        raw = {"enabled": False, "live_trading": True}

        config = SystemConfig.model_validate(raw)

        assert config.enabled is False
        assert config.live_trading is True
        # Defaults for the rest
        assert config.timezone == "America/Los_Angeles"
        assert config.market_open == "06:30"
        assert config.market_close == "13:00"
        assert config.announce_trades is True
        assert config.mock_rth_start_time is None

    def test_mock_rth_start_time_optional(self):
        """mock_rth_start_time can be None or a string."""
        config_none = SystemConfig(mock_rth_start_time=None)
        assert config_none.mock_rth_start_time is None

        config_set = SystemConfig(mock_rth_start_time="07:00")
        assert config_set.mock_rth_start_time == "07:00"
