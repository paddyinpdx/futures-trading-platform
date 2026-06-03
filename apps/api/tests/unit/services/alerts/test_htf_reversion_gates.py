from schemas.trading_profiles import HTFPVTSWPAlertConfig, LRCTAGAlertConfig
from services.alerts._htf_reversion_gates import direction_blocks


class TestDirectionBlocks:
    def test_both_directions_allowed_by_default(self):
        for d in ("bullish", "bearish"):
            assert direction_blocks(["bullish", "bearish"], d) is False

    def test_bear_only_blocks_bullish(self):
        assert direction_blocks(["bearish"], "bullish") is True
        assert direction_blocks(["bearish"], "bearish") is False

    def test_bull_only_blocks_bearish(self):
        assert direction_blocks(["bullish"], "bearish") is True
        assert direction_blocks(["bullish"], "bullish") is False

    def test_empty_blocks_both(self):
        assert direction_blocks([], "bullish") is True
        assert direction_blocks([], "bearish") is True


class TestEnabledDirectionsSchemaDefault:
    def test_lrctag_defaults_to_both(self):
        assert LRCTAGAlertConfig().enabled_directions == ["bullish", "bearish"]

    def test_htfpvtswp_defaults_to_both(self):
        assert HTFPVTSWPAlertConfig().enabled_directions == ["bullish", "bearish"]

    def test_bear_only_round_trips(self):
        cfg = LRCTAGAlertConfig(enabled_directions=["bearish"])
        assert cfg.enabled_directions == ["bearish"]

    def test_invalid_direction_rejected(self):
        import pytest
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            LRCTAGAlertConfig(enabled_directions=["long"])
