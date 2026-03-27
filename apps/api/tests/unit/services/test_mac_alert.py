"""
Unit tests for MAC (Moving Average Cross) alert parsing and routing.

Tests cover:
- MAC alert parsing: MAC|TICKER|DIR|PATTERN|PRICE
- Alert type routing (MAC classified as trade alert)
- is_context_alert returns False for MAC
- MACAlertTypeConfig schema validation
- Same-direction policy logic
"""

import pytest

pydantic = pytest.importorskip("pydantic", reason="pydantic required")

from services.alerts._parser import is_context_alert, parse_trade_alert


class TestMACAlertParsing:
    """Test MAC alert format: MAC|TICKER|DIR|PATTERN|PRICE."""

    def test_bullish_mac_golden_cross(self):
        result = parse_trade_alert("MAC|MNQ1!|bullish|Golden Cross|25699.25")
        assert result["source"] == "MAC"
        assert result["ticker"] == "MNQ"
        assert result["direction"] == "bullish"
        assert result["pattern_type"] == "Golden Cross"
        assert result["price"] == pytest.approx(25699.25)

    def test_bearish_mac_death_cross(self):
        result = parse_trade_alert("MAC|MES1!|bearish|Death Cross|6048.75")
        assert result["source"] == "MAC"
        assert result["ticker"] == "MES"
        assert result["direction"] == "bearish"
        assert result["pattern_type"] == "Death Cross"
        assert result["price"] == pytest.approx(6048.75)

    def test_mac_ticker_without_bang(self):
        result = parse_trade_alert("MAC|SPX|bullish|Golden Cross|5975.50")
        assert result["ticker"] == "SPX"

    def test_mac_no_metadata(self):
        """MAC alerts have no metadata (unlike REV which has confidence, candle data)."""
        result = parse_trade_alert("MAC|MNQ|bullish|Golden Cross|25000.00")
        assert result.get("metadata") is None

    def test_mac_malformed_no_price(self):
        """MAC with only 3 fields should not parse price."""
        result = parse_trade_alert("MAC|MNQ|bullish")
        assert result["source"] == "MAC"
        assert result["ticker"] == "MNQ"
        assert result["price"] is None

    def test_mac_is_not_context_alert(self):
        """MAC should NOT be classified as a context alert."""
        assert is_context_alert("MAC|MNQ1!|bullish|Golden Cross|25699.25") is False

    def test_ma_is_context_alert(self):
        """MA (daily moving average levels) SHOULD be classified as context alert."""
        assert is_context_alert("MA|MNQ1!|D8EMA|26022.96") is True


class TestMACAlertTypeRouting:
    """Test that MAC is correctly classified as a trade alert (not context)."""

    def test_mac_parsed_as_trade_alert(self):
        """MAC should parse with source='MAC' (trade alert, not context)."""
        result = parse_trade_alert("MAC|MNQ1!|bullish|Golden Cross|25699.25")
        assert result["source"] == "MAC"
        assert result["direction"] == "bullish"

    def test_mac_not_context_alert(self):
        assert is_context_alert("MAC|MNQ1!|bullish|Golden Cross|25699.25") is False

    def test_ma_is_context_alert(self):
        """MA (daily levels) is a CONTEXT alert, not a trade alert."""
        assert is_context_alert("MA|MNQ1!|D8EMA|26022.96") is True


class TestMACAlertTypeConfig:
    """Test MACAlertTypeConfig schema validation."""

    def test_default_config(self):
        from schemas.trading_profiles import MACAlertTypeConfig

        cfg = MACAlertTypeConfig()
        assert cfg.enabled is True
        assert cfg.same_dir_policy == "tp_continuation"
        assert cfg.exit_settings is None
        assert cfg.allowed_windows == []

    def test_same_dir_policy_values(self):
        from schemas.trading_profiles import MACAlertTypeConfig

        for policy in ("strict", "tp_continuation", "any_after_exit"):
            cfg = MACAlertTypeConfig(same_dir_policy=policy)
            assert cfg.same_dir_policy == policy

    def test_invalid_same_dir_policy(self):
        from schemas.trading_profiles import MACAlertTypeConfig

        with pytest.raises(pydantic.ValidationError):
            MACAlertTypeConfig(same_dir_policy="invalid")

    def test_mac_exit_settings(self):
        from schemas.trading_profiles import (
            MACAlertTypeConfig,
            MACExitSettings,
            MACSMAExit,
            MACTakeProfitTarget,
        )

        cfg = MACAlertTypeConfig(
            exit_settings=MACExitSettings(
                tp1=MACTakeProfitTarget(points=40, quantity=1),
                tp2=MACTakeProfitTarget(points=100, quantity=2),
                sma_exit=MACSMAExit(enabled=True, period=200, threshold_points=5),
            )
        )
        assert cfg.exit_settings is not None
        assert cfg.exit_settings.tp1.points == 40
        assert cfg.exit_settings.tp1.quantity == 1
        assert cfg.exit_settings.tp2.points == 100
        assert cfg.exit_settings.tp2.quantity == 2
        assert cfg.exit_settings.sma_exit.enabled is True
        assert cfg.exit_settings.sma_exit.period == 200

    def test_mac_in_alert_types_settings(self):
        from schemas.trading_profiles import AlertTypesSettings

        settings = AlertTypesSettings()
        assert settings.mac.enabled is False
        assert settings.mac.same_dir_policy == "tp_continuation"

    def test_mac_enabled_counts_for_validation(self):
        """MAC alone should satisfy at_least_one_enabled."""
        from schemas.trading_profiles import AlertTypesSettings, MACAlertTypeConfig

        settings = AlertTypesSettings(
            rev={"enabled": False},
            mac=MACAlertTypeConfig(enabled=True),
            fvgrev={"enabled": False},
        )
        assert settings.mac.enabled is True

    def test_mac_not_stripped_from_stored_jsonb(self):
        """MAC should NOT be stripped by strip_removed_alert_types."""
        from schemas.trading_profiles import AlertTypesSettings

        data = {"rev": {"enabled": True}, "mac": {"enabled": True, "same_dir_policy": "strict"}}
        settings = AlertTypesSettings.model_validate(data)
        assert settings.mac.enabled is True
        assert settings.mac.same_dir_policy == "strict"

    def test_removed_types_still_stripped(self):
        """ORB, HLS, etc. should still be stripped."""
        from schemas.trading_profiles import AlertTypesSettings

        data = {"rev": {"enabled": True}, "orb": {"enabled": True}, "hls": {"enabled": True}}
        settings = AlertTypesSettings.model_validate(data)
        assert not hasattr(settings, "orb")
        assert not hasattr(settings, "hls")


class TestMACDataAvailability:
    """Test MAC is in ALERT_TYPE_TO_SOURCES mapping."""

    def test_mac_in_alert_type_mapping(self):
        from services.data_availability import ALERT_TYPE_TO_SOURCES

        assert "mac" in ALERT_TYPE_TO_SOURCES
        assert ALERT_TYPE_TO_SOURCES["mac"] == ["MAC"]


class TestOnSessionStart:
    """Test get_on_session_start helper."""

    def test_after_1500_returns_today(self):
        from datetime import datetime

        import pytz

        from services.trading._level_tag import get_on_session_start

        pst = pytz.timezone("America/Los_Angeles")
        t = pst.localize(datetime(2026, 3, 17, 17, 30, 0))
        result = get_on_session_start(t)
        assert result.hour == 15
        assert result.minute == 0
        assert result.day == 17

    def test_before_0630_returns_yesterday(self):
        from datetime import datetime

        import pytz

        from services.trading._level_tag import get_on_session_start

        pst = pytz.timezone("America/Los_Angeles")
        t = pst.localize(datetime(2026, 3, 18, 3, 0, 0))
        result = get_on_session_start(t)
        assert result.hour == 15
        assert result.minute == 0
        assert result.day == 17
