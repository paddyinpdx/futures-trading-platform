"""
Cross-Ticker Level Congestion Tests

Tests for the cross-ticker level congestion feature:
- convert_sibling_levels(): price conversion and xt: namespacing
- is_eligible_level() / get_tier(): xt: prefix handling
- is_level_fresh_for_date(): xt: prefix stripping
- build_opposing_candidates(): distance inflation
- check_congestion(): end-to-end with cross-ticker levels
- TradeAlertQualifier.process(): integration through qualification pipeline
"""

import pytest
from datetime import date, datetime
from typing import Any, cast

pydantic = pytest.importorskip("pydantic", reason="pydantic required")

from constants.market import PT_TZ
from domain.types import (
    LevelLookupDict,
    ParsedTradeAlertDict,
    QualificationConfigDict,
)
from services.trading._level_tiers import (
    build_opposing_candidates,
    check_congestion,
    convert_sibling_levels,
    get_tier,
    is_eligible_level,
    is_level_fresh_for_date,
)
from services.trading._qualification import TradeAlertQualificationResult, TradeAlertQualifier

PT = PT_TZ
TRADING_DATE = date(2026, 3, 10)  # Tuesday
ALERT_TIME = PT.localize(datetime(2026, 3, 10, 8, 0))


def _make_level(price: float, name: str = "", ticker: str = "MNQ") -> LevelLookupDict:
    return LevelLookupDict(
        price=price,
        display_name=name or "test",
        created_at=ALERT_TIME,
        ticker=ticker,
    )


# =============================================================================
# convert_sibling_levels()
# =============================================================================


class TestConvertSiblingLevels:
    """Test price conversion and xt: namespacing."""

    def test_basic_conversion(self):
        """MNQ levels converted to MES price space via ratio."""
        sibling = {"D8EMA": _make_level(22000.0, "D8EMA")}
        # MES=6000, MNQ=22000 → ratio = 6000/22000
        ratio = 6000.0 / 22000.0
        result = convert_sibling_levels(sibling, ratio, "MNQ")

        assert "xt:D8EMA" in result
        assert result["xt:D8EMA"]["price"] == pytest.approx(6000.0)
        assert result["xt:D8EMA"]["ticker"] == "MNQ"
        assert result["xt:D8EMA"]["display_name"] == "XT D8EMA"

    def test_multiple_levels(self):
        """All sibling levels are converted."""
        sibling = {
            "D8EMA": _make_level(22000.0),
            "poc": _make_level(21900.0),
        }
        ratio = 6000.0 / 22000.0
        result = convert_sibling_levels(sibling, ratio, "MNQ")

        assert len(result) == 2
        assert "xt:D8EMA" in result
        assert "xt:poc" in result
        assert result["xt:poc"]["price"] == pytest.approx(21900.0 * ratio)

    def test_preserves_created_at(self):
        """created_at from sibling is preserved."""
        ts = ALERT_TIME
        sibling = {"D8EMA": _make_level(22000.0)}
        result = convert_sibling_levels(sibling, 1.0, "MNQ")
        assert result["xt:D8EMA"]["created_at"] == ts

    def test_handles_float_levels(self):
        """Handles simple float values (not dicts)."""
        sibling: dict[str, Any] = {"D8EMA": 22000.0}
        ratio = 6000.0 / 22000.0
        result = convert_sibling_levels(sibling, ratio, "MNQ")

        assert "xt:D8EMA" in result
        assert result["xt:D8EMA"]["price"] == pytest.approx(6000.0)

    def test_skips_invalid_entries(self):
        """Skips levels with non-numeric prices."""
        sibling: dict[str, Any] = {
            "D8EMA": _make_level(22000.0),
            "bad": "not_a_number",
        }
        result = convert_sibling_levels(sibling, 1.0, "MNQ")
        assert len(result) == 1
        assert "xt:D8EMA" in result


# =============================================================================
# xt: prefix handling in tier functions
# =============================================================================


class TestXTPrefixHandling:
    """is_eligible_level() and get_tier() handle xt: prefix."""

    def test_eligible_with_prefix(self):
        assert is_eligible_level("xt:D8EMA") is True
        assert is_eligible_level("xt:poc") is True
        assert is_eligible_level("xt:prior_rth_high") is True

    def test_not_eligible_with_prefix(self):
        assert is_eligible_level("xt:bogus_level") is False

    def test_tier_preserved_through_prefix(self):
        # D8EMA is Tier 1
        assert get_tier("xt:D8EMA") == 1
        assert get_tier("D8EMA") == 1
        # poc is Tier 2
        assert get_tier("xt:poc") == 2
        assert get_tier("poc") == 2
        # rvw_w is Tier 3
        assert get_tier("xt:rvw_w") == 3

    def test_freshness_strips_prefix(self):
        """xt: prefix is stripped for PRIOR_DAY_LEVELS check."""
        # prior_rth_high is in PRIOR_DAY_LEVELS — fresh if from prev trading day
        # Use Tuesday→Wednesday (no weekend gap)
        created = PT.localize(datetime(2026, 3, 10, 15, 0))  # Tuesday
        trading_date = date(2026, 3, 11)  # Wednesday
        # Both with and without prefix should match
        assert is_level_fresh_for_date("xt:prior_rth_high", created, trading_date, "MES")
        assert is_level_fresh_for_date("prior_rth_high", created, trading_date, "MES")


# =============================================================================
# Distance inflation in build_opposing_candidates()
# =============================================================================


class TestDistanceInflation:
    """Cross-ticker levels have distance inflated by 1/weight."""

    def test_inflated_distance(self):
        """xt: level at 6 pts with weight 0.5 → effective 12 pts."""
        levels = {
            "xt:D8EMA": _make_level(6006.0, ticker="MNQ"),  # 6 pts above 6000
        }
        candidates = build_opposing_candidates(
            levels, "bullish", 6000.0, TRADING_DATE, ticker="MES", cross_ticker_weight=0.5
        )
        assert len(candidates) == 1
        name, _price, _tier, distance = candidates[0]
        assert name == "xt:D8EMA"
        assert distance == pytest.approx(12.0)  # 6 / 0.5

    def test_no_inflation_at_weight_1(self):
        """Weight 1.0 means no inflation."""
        levels = {
            "xt:D8EMA": _make_level(6006.0, ticker="MNQ"),
        }
        candidates = build_opposing_candidates(
            levels, "bullish", 6000.0, TRADING_DATE, ticker="MES", cross_ticker_weight=1.0
        )
        assert len(candidates) == 1
        assert candidates[0][3] == pytest.approx(6.0)

    def test_native_levels_unaffected(self):
        """Native (non-xt:) levels are NOT inflated."""
        levels = {
            "D8EMA": _make_level(6006.0, ticker="MES"),
        }
        candidates = build_opposing_candidates(
            levels, "bullish", 6000.0, TRADING_DATE, ticker="MES", cross_ticker_weight=0.5
        )
        assert len(candidates) == 1
        assert candidates[0][3] == pytest.approx(6.0)  # Not inflated

    def test_mixed_native_and_cross(self):
        """Both native and cross-ticker levels in same candidate list."""
        levels: dict[str, Any] = {
            "D8EMA": _make_level(6006.0, ticker="MES"),
            "xt:poc": _make_level(6006.0, ticker="MNQ"),
        }
        candidates = build_opposing_candidates(
            levels, "bullish", 6000.0, TRADING_DATE, ticker="MES", cross_ticker_weight=0.5
        )
        assert len(candidates) == 2
        by_name = {c[0]: c for c in candidates}
        # Native: raw distance
        assert by_name["D8EMA"][3] == pytest.approx(6.0)
        # Cross-ticker: inflated distance
        assert by_name["xt:poc"][3] == pytest.approx(12.0)


# =============================================================================
# check_congestion() end-to-end
# =============================================================================


class TestCheckCongestionCrossTicker:
    """End-to-end congestion checks with cross-ticker levels."""

    def test_cross_ticker_blocks_when_close(self):
        """Cross-ticker T1 level within effective distance blocks."""
        levels: dict[str, Any] = {
            "xt:D8EMA": _make_level(6004.0, ticker="MNQ"),  # 4 pts away
        }
        # weight=0.5 → effective = 4/0.5 = 8 pts, congestion_distance=10 → blocks
        result = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6000.0,
            current_date=TRADING_DATE,
            ticker="MES",
            congestion_distance=10.0,
            cross_ticker_weight=0.5,
        )
        assert result is not None
        assert "xt:D8EMA" in result["reason"]

    def test_cross_ticker_passes_when_muted(self):
        """Cross-ticker T1 level outside effective distance passes."""
        levels: dict[str, Any] = {
            "xt:D8EMA": _make_level(6006.0, ticker="MNQ"),  # 6 pts away
        }
        # weight=0.5 → effective = 6/0.5 = 12 pts, congestion_distance=10 → passes
        result = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6000.0,
            current_date=TRADING_DATE,
            ticker="MES",
            congestion_distance=10.0,
            cross_ticker_weight=0.5,
        )
        assert result is None

    def test_native_still_blocks_at_same_distance(self):
        """Native level at same raw distance (6 pts) still blocks."""
        levels: dict[str, Any] = {
            "D8EMA": _make_level(6006.0, ticker="MES"),
        }
        result = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6000.0,
            current_date=TRADING_DATE,
            ticker="MES",
            congestion_distance=10.0,
            cross_ticker_weight=0.5,  # Only affects xt: levels
        )
        assert result is not None

    def test_default_weight_no_inflation(self):
        """Default weight=1.0 means no inflation."""
        levels: dict[str, Any] = {
            "xt:D8EMA": _make_level(6006.0, ticker="MNQ"),
        }
        result = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6000.0,
            current_date=TRADING_DATE,
            ticker="MES",
            congestion_distance=10.0,
            # cross_ticker_weight defaults to 1.0
        )
        assert result is not None  # 6 pts < 10 → blocks

    def test_cross_ticker_cluster_with_native(self):
        """Cross-ticker T3 + native T3 can form a cluster."""
        levels: dict[str, Any] = {
            "rvw_w": _make_level(6004.0, ticker="MES"),  # T3, 4 pts
            "xt:rvw_w": _make_level(6005.0, ticker="MNQ"),  # T3, 5 pts raw → 10 pts eff
        }
        # With weight=0.5: xt:rvw_w effective distance = 10 pts
        # Cluster distance between the two: 10 - 4 = 6 pts
        # With cluster_distance=7, they cluster. Center = (4 + 10)/2 = 7 pts, within congestion=10
        result = check_congestion(
            levels=levels,
            direction="bullish",
            reference_price=6000.0,
            current_date=TRADING_DATE,
            ticker="MES",
            congestion_distance=10.0,
            cluster_distance=7.0,
            cross_ticker_weight=0.5,
        )
        assert result is not None
        assert "clustered" in result["reason"]


# =============================================================================
# Qualification pipeline integration
# =============================================================================


class TestQualificationCrossTicker:
    """Cross-ticker levels integrated through TradeAlertQualifier.process()."""

    def _make_qualifier(self, cross_ticker_cfg: dict[str, Any]) -> TradeAlertQualifier:
        config: dict[str, Any] = {
            "gates": {
                "level_congestion": {
                    "enabled": True,
                    "cross_ticker": cross_ticker_cfg,
                },
            },
        }
        return TradeAlertQualifier(cast(QualificationConfigDict, config), PT)

    def _qualify(
        self,
        qualifier: TradeAlertQualifier,
        direction: str = "bullish",
        price: float = 6000.0,
        levels: dict[str, Any] | None = None,
        sibling_levels: dict[str, Any] | None = None,
        sibling_price: float | None = None,
        sibling_ticker: str | None = None,
    ) -> TradeAlertQualificationResult:
        alert: dict[str, Any] = {"direction": direction, "price": price, "source": "REV"}
        return qualifier.process(
            cast(ParsedTradeAlertDict, alert),
            levels or {},
            price,
            level_ticker="MES",
            alert_time=ALERT_TIME,
            sibling_levels=sibling_levels,
            sibling_price=sibling_price,
            sibling_ticker=sibling_ticker,
        )

    def test_cross_ticker_blocks_through_pipeline(self):
        """Cross-ticker level blocks via full qualification pipeline."""
        q = self._make_qualifier({"enabled": True, "ticker": "MNQ", "weight": 0.5})

        # MNQ D8EMA at 22080, MNQ price = 22000, MES price = 6000
        # Converted: 22080 * (6000/22000) = 6021.8 → 21.8 pts away
        # Effective: 21.8 / 0.5 = 43.6 pts → outside default 10 pt congestion → passes

        # But if MNQ level is very close:
        # MNQ D8EMA at 22010, converted = 22010 * (6000/22000) = 6002.7 → 2.7 pts
        # Effective: 2.7 / 0.5 = 5.5 pts → within 10 → blocks
        sibling_levels = {"D8EMA": _make_level(22010.0, "D8EMA", "MNQ")}
        result = self._qualify(
            q,
            sibling_levels=sibling_levels,
            sibling_price=22000.0,
            sibling_ticker="MNQ",
        )
        assert result.action == "skip"
        assert "level_congestion" in (result.skip_reason or "")

    def test_cross_ticker_passes_when_far(self):
        """Cross-ticker level outside effective distance passes."""
        q = self._make_qualifier({"enabled": True, "ticker": "MNQ", "weight": 0.5})

        # MNQ level far away: 22200, converted = 22200*(6000/22000) ≈ 6054.5 → 54.5 pts
        # Effective: 54.5 / 0.5 = 109 pts → way outside → passes
        sibling_levels = {"D8EMA": _make_level(22200.0, "D8EMA", "MNQ")}
        result = self._qualify(
            q,
            sibling_levels=sibling_levels,
            sibling_price=22000.0,
            sibling_ticker="MNQ",
        )
        assert result.action == "trade"

    def test_disabled_cross_ticker_no_effect(self):
        """Disabled cross-ticker has no effect even with sibling data."""
        q = self._make_qualifier({"enabled": False, "ticker": "MNQ", "weight": 0.5})

        # Close sibling level that would block if enabled
        sibling_levels = {"D8EMA": _make_level(22005.0, "D8EMA", "MNQ")}
        result = self._qualify(
            q,
            sibling_levels=sibling_levels,
            sibling_price=22000.0,
            sibling_ticker="MNQ",
        )
        assert result.action == "trade"

    def test_no_sibling_data_degrades_gracefully(self):
        """Missing sibling data doesn't block or error."""
        q = self._make_qualifier({"enabled": True, "ticker": "MNQ", "weight": 0.5})
        result = self._qualify(
            q,
            sibling_levels=None,
            sibling_price=None,
            sibling_ticker="MNQ",
        )
        assert result.action == "trade"

    def test_qualification_logs_include_cross_ticker(self):
        """Qualification logs show cross-ticker merge info."""
        q = self._make_qualifier({"enabled": True, "ticker": "MNQ", "weight": 0.5})
        sibling_levels = {"D8EMA": _make_level(22200.0, "D8EMA", "MNQ")}
        result = self._qualify(
            q,
            sibling_levels=sibling_levels,
            sibling_price=22000.0,
            sibling_ticker="MNQ",
        )
        assert result.qualification_logs is not None
        merged_log = [l for l in result.qualification_logs if "merged" in l and "cross-ticker" in l]
        assert len(merged_log) == 1
        assert "MNQ" in merged_log[0]
