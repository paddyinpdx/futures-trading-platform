"""
Unit tests for POWER_FAMILY constants and routing tables for the
power-move.pine integration.

Covers:
- constants.market.POWER_FAMILY membership and same_source_family() behavior
- shared.alert_constants.TRADE_ALERT_SOURCES contains PWR/PIN/VREV/RCLM/CMB (and ORB removed)
- services.data_availability.ALERT_TYPE_TO_SOURCES has pwr only (pin/vrev/rclm/cmb are TTS-only)
- services.data_availability.TTS_ONLY_SOURCES = {PIN, VREV, RCLM, CMB, BBREV_CROSS_SPX, BBREV_DIV_SPX}
- routers.alerts_backfill.SOURCE_TO_TYPE routes PWR/PIN/VREV/RCLM/CMB to trade_alerts
"""

import pytest

pydantic = pytest.importorskip("pydantic", reason="pydantic required")


class TestPowerFamilyConstant:
    """POWER_FAMILY constant + same_source_family interactions."""

    def test_power_family_contains_pwr_only(self):
        """Currently {PWR} — PIN is an independent trade source; VREV/RCLM are TTS-only."""
        from constants.market import POWER_FAMILY

        assert "PWR" in POWER_FAMILY
        assert "PIN" not in POWER_FAMILY
        assert "VREV" not in POWER_FAMILY
        assert "RCLM" not in POWER_FAMILY
        assert "ORB" not in POWER_FAMILY

    def test_same_source_family_pwr_pwr(self):
        """PWR/PWR is the same family (mutual close)."""
        from constants.market import same_source_family

        assert same_source_family("PWR", "PWR") is True

    def test_same_source_family_pwr_fvgrev_false(self):
        """PWR and FVGREV are different families."""
        from constants.market import same_source_family

        assert same_source_family("PWR", "FVGREV") is False
        assert same_source_family("PWR", "BBREV_CROSS") is False


class TestTradeAlertSources:
    """shared.alert_constants.TRADE_ALERT_SOURCES — webhook routing."""

    def test_pwr_is_trade_alert_source(self):
        from shared.alert_constants import TRADE_ALERT_SOURCES

        assert "PWR" in TRADE_ALERT_SOURCES

    def test_pin_is_trade_alert_source(self):
        from shared.alert_constants import TRADE_ALERT_SOURCES

        assert "PIN" in TRADE_ALERT_SOURCES

    def test_vrev_is_trade_alert_source(self):
        """VREV is stored in trade_alerts for TTS/visibility but never opens trades."""
        from shared.alert_constants import TRADE_ALERT_SOURCES

        assert "VREV" in TRADE_ALERT_SOURCES

    def test_rclm_is_trade_alert_source(self):
        """RCLM is stored in trade_alerts for TTS/visibility but never opens trades."""
        from shared.alert_constants import TRADE_ALERT_SOURCES

        assert "RCLM" in TRADE_ALERT_SOURCES

    def test_cmb_is_trade_alert_source(self):
        """CMB is stored in trade_alerts for TTS/visibility but never opens trades."""
        from shared.alert_constants import TRADE_ALERT_SOURCES

        assert "CMB" in TRADE_ALERT_SOURCES

    def test_orb_removed_from_trade_alert_sources(self):
        """ORB was retired — must NOT be a trade alert source."""
        from shared.alert_constants import TRADE_ALERT_SOURCES

        assert "ORB" not in TRADE_ALERT_SOURCES

    def test_pwr_routes_via_get_alert_type(self):
        """The dispatcher classifies PWR as a trade alert (not context/proximity)."""
        from shared.alert_constants import get_alert_type

        msg = "PWR|123456|MNQ1!|bullish|2.45|2.87|0.15|y|100|110|99|107|0"
        assert get_alert_type(msg) == "trade"


class TestAlertTypeToSourcesMapping:
    """services.data_availability.ALERT_TYPE_TO_SOURCES — qualifier alert-type lookup."""

    def test_pwr_mapping(self):
        from services.data_availability import ALERT_TYPE_TO_SOURCES

        assert ALERT_TYPE_TO_SOURCES["pwr"] == ["PWR"]

    def test_pin_not_in_alert_type_mapping(self):
        """PIN must not be a trade-opening alert type; it's TTS-only."""
        from services.data_availability import ALERT_TYPE_TO_SOURCES

        assert "pin" not in ALERT_TYPE_TO_SOURCES

    def test_vrev_not_in_alert_type_mapping(self):
        """VREV must not be a trade-opening alert type; it's TTS-only."""
        from services.data_availability import ALERT_TYPE_TO_SOURCES

        assert "vrev" not in ALERT_TYPE_TO_SOURCES

    def test_rclm_not_in_alert_type_mapping(self):
        """RCLM must not be a trade-opening alert type; it's TTS-only."""
        from services.data_availability import ALERT_TYPE_TO_SOURCES

        assert "rclm" not in ALERT_TYPE_TO_SOURCES

    def test_cmb_not_in_alert_type_mapping(self):
        """CMB must not be a trade-opening alert type; it's TTS-only."""
        from services.data_availability import ALERT_TYPE_TO_SOURCES

        assert "cmb" not in ALERT_TYPE_TO_SOURCES

    def test_orb_mapping_removed(self):
        from services.data_availability import ALERT_TYPE_TO_SOURCES

        assert "orb" not in ALERT_TYPE_TO_SOURCES


class TestTtsOnlySources:
    """services.data_availability.TTS_ONLY_SOURCES — never open trades."""

    def test_tts_only_sources_contents(self):
        from services.data_availability import TTS_ONLY_SOURCES

        assert TTS_ONLY_SOURCES == frozenset(
            {"PIN", "VREV", "RCLM", "CMB", "BBREV_CROSS_SPX", "BBREV_DIV_SPX"}
        )

    def test_tts_only_sources_included_in_display_pairs(self):
        """get_all_source_ticker_pairs must include PIN/VREV/RCLM so they're visible
        on the Alerts page even though they're not configurable on the profile."""
        from services.data_availability import get_all_source_ticker_pairs
        from tests.unit.conftest import make_profile_settings

        settings = make_profile_settings(ticker="MES")
        pairs = get_all_source_ticker_pairs(settings)
        assert ("PIN", "MES") in pairs
        assert ("VREV", "MES") in pairs
        assert ("RCLM", "MES") in pairs
        assert ("PWR", "MES") in pairs


class TestBackfillSourceToType:
    """routers.alerts_backfill.SOURCE_TO_TYPE — CSV backfill routing.

    Critical: PWR/VREV/RCLM rows must route to the trade_alerts table.
    The CSV upload routing class of bug (CLAUDE-testing.md anchor) is the
    direct precedent for this test.
    """

    def test_pwr_routes_to_trade_alerts(self):
        from routers.alerts_backfill import SOURCE_TO_TYPE

        assert SOURCE_TO_TYPE["PWR"] == "trade_alerts"

    def test_pin_routes_to_trade_alerts(self):
        from routers.alerts_backfill import SOURCE_TO_TYPE

        assert SOURCE_TO_TYPE["PIN"] == "trade_alerts"

    def test_vrev_routes_to_trade_alerts(self):
        from routers.alerts_backfill import SOURCE_TO_TYPE

        assert SOURCE_TO_TYPE["VREV"] == "trade_alerts"

    def test_rclm_routes_to_trade_alerts(self):
        from routers.alerts_backfill import SOURCE_TO_TYPE

        assert SOURCE_TO_TYPE["RCLM"] == "trade_alerts"

    def test_cmb_routes_to_trade_alerts(self):
        from routers.alerts_backfill import SOURCE_TO_TYPE

        assert SOURCE_TO_TYPE["CMB"] == "trade_alerts"

    def test_detect_type_from_pwr_csv_row(self):
        """End-to-end: a real CSV row with PWR prefix routes to trade_alerts."""
        from routers.alerts_backfill import detect_type_from_source_prefix

        row_msg = "2026-01-07T06:35:00,PWR|796200|MNQ1!|bullish|3.54|4.34|0.01|y|26004.25|26036.25|25984.5|26035.75|0"
        assert detect_type_from_source_prefix(row_msg) == "trade_alerts"

    def test_detect_type_from_vrev_csv_row(self):
        from routers.alerts_backfill import detect_type_from_source_prefix

        row_msg = "2026-02-11T07:30:00,VREV|111111|MNQ1!|bullish|1.50|2.00|0.10|n|25400|25420|25390|25418|0"
        assert detect_type_from_source_prefix(row_msg) == "trade_alerts"

    def test_detect_type_from_rclm_csv_row(self):
        from routers.alerts_backfill import detect_type_from_source_prefix

        row_msg = "2026-03-09T07:35:00,RCLM|333333|MNQ1!|bullish|0.80|0.60|0.40|n|24500|24510|24490|24505|0"
        assert detect_type_from_source_prefix(row_msg) == "trade_alerts"
