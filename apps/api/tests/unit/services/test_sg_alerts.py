"""
Unit tests for SpotGamma (SG) context alert integration.

Coverage:
- TestSGParsing: parse_context_alert routes SG correctly, uses SG_DISPLAY_NAMES.
- TestSGFreshness: is_level_fresh_for_date applies strict same-trading-day rule
  to sg_* names (no prior-day grace).
- TestSGRegistration: every sg_* in CONTEXT_ALERT_SOURCES / LEVEL_SOURCES has a
  display name, every tier-classified sg_* is registered.
- TestSGRoutingViaSharedConstants: 'SG' classifies as a context alert.
"""

from datetime import date, datetime, timedelta

import pytest

pydantic = pytest.importorskip("pydantic", reason="pydantic required")

from constants.levels import (
    ALL_TIERED_LEVELS,
    LEVEL_SOURCES,
    PRIOR_DAY_LEVELS,
    TIER_1_LEVELS,
    TIER_2_LEVELS,
    TIER_3_LEVELS,
)
from services.alerts._parser import (
    SG_DISPLAY_NAMES,
    is_context_alert,
    parse_context_alert,
)
from services.trading._level_tiers import is_level_fresh_for_date

# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------

# Realistic SG alert payload modeled after the indicator's actual webhook
SG_SPX_MSG = (
    "SG|SPX"
    "|sg_vt:7395.00"
    "|sg_pivot:7390.00"
    "|sg_combo_1:7499.00"
    "|sg_combo_2:7603.00"
    "|sg_combo_3:7447.00"
    "|sg_combo_4:7477.00"
    "|sg_implied_move_high:7441.59"
    "|sg_implied_move_low:7348.41"
    "|sg_call_wall:7500.00"
    "|sg_put_wall:7330.00"
    "|sg_zero_gamma:7304.00"
    "|sg_large_gamma_1:7000.00"
    "|sg_large_gamma_2:7400.00"
    "|sg_large_gamma_3:7500.00"
    "|sg_large_gamma_4:7300.00"
)


# ---------------------------------------------------------------------------
# TestSGParsing — verifies the SG branch in parse_context_alert dispatches
# correctly and applies SG_DISPLAY_NAMES.
# ---------------------------------------------------------------------------


class TestSGParsing:
    def test_parses_as_levels_type_with_sg_source(self):
        result = parse_context_alert(SG_SPX_MSG)
        assert result is not None, "SG message should parse"
        assert result["type"] == "levels"
        assert result["source"] == "SG"
        assert result["ticker"] == "SPX"

    def test_all_levels_present(self):
        result = parse_context_alert(SG_SPX_MSG)
        assert result is not None
        levels = result["levels"]
        # Every sg_* key in the message should appear in the parsed levels.
        expected_names = {
            "sg_vt",
            "sg_pivot",
            "sg_combo_1",
            "sg_combo_2",
            "sg_combo_3",
            "sg_combo_4",
            "sg_implied_move_high",
            "sg_implied_move_low",
            "sg_call_wall",
            "sg_put_wall",
            "sg_zero_gamma",
            "sg_large_gamma_1",
            "sg_large_gamma_2",
            "sg_large_gamma_3",
            "sg_large_gamma_4",
        }
        assert set(levels.keys()) == expected_names

    def test_prices_parsed_as_floats(self):
        result = parse_context_alert(SG_SPX_MSG)
        assert result is not None
        levels = result["levels"]
        assert levels["sg_vt"]["price"] == pytest.approx(7395.00)
        assert levels["sg_pivot"]["price"] == pytest.approx(7390.00)
        assert levels["sg_implied_move_high"]["price"] == pytest.approx(7441.59)
        assert levels["sg_call_wall"]["price"] == pytest.approx(7500.00)

    def test_display_names_applied_from_sg_dict(self):
        result = parse_context_alert(SG_SPX_MSG)
        assert result is not None
        levels = result["levels"]
        # Spot-check display names from SG_DISPLAY_NAMES propagate
        assert levels["sg_vt"]["display_name"] == "Vol Trigger / Hedge Wall"
        assert levels["sg_pivot"]["display_name"] == "SG Pivot"
        assert levels["sg_call_wall"]["display_name"] == "Call Wall"
        assert levels["sg_combo_1"]["display_name"] == "Combo 1"
        assert levels["sg_large_gamma_4"]["display_name"] == "Large Gamma 4"

    def test_mes_ticker_routes_through_sg_branch(self):
        # The indicator fires three alerts; MES has its own ticker line.
        msg = "SG|MES1!|sg_vt:7415.73|sg_pivot:7410.73"
        result = parse_context_alert(msg)
        assert result is not None
        assert result["type"] == "levels"
        assert result["source"] == "SG"
        # Normalizer strips the bang
        assert result["ticker"] == "MES"
        assert result["levels"]["sg_vt"]["price"] == pytest.approx(7415.73)

    def test_mnq_derived_pivot_routes_normally(self):
        # Derived pivot is just another sg_pivot value as far as the parser is concerned
        msg = "SG|MNQ1!|sg_vt:29023.63|sg_pivot:28992.50"
        result = parse_context_alert(msg)
        assert result is not None
        assert result["ticker"] == "MNQ"
        assert result["levels"]["sg_pivot"]["price"] == pytest.approx(28992.50)

    def test_subset_of_levels_parses_partial(self):
        # When the indicator can't compute some values (e.g., IM band missing prior_close),
        # the message has fewer fields. Parser must still succeed.
        msg = "SG|SPX|sg_vt:7395.00|sg_pivot:7390.00"
        result = parse_context_alert(msg)
        assert result is not None
        assert result["type"] == "levels"
        assert set(result["levels"].keys()) == {"sg_vt", "sg_pivot"}


# ---------------------------------------------------------------------------
# TestSGFreshness — is_level_fresh_for_date applies strict same-trading-day rule
# to sg_* names. Unlike KDL prior-day levels, SG should NOT be fresh when
# created on a different trading day.
# ---------------------------------------------------------------------------


def _pt_dt(d: date, hour: int = 6, minute: int = 40) -> datetime:
    """Build a UTC-aware datetime at the given PT hour/minute on `d`."""
    from constants.market import PT_TZ

    return datetime(d.year, d.month, d.day, hour, minute, tzinfo=PT_TZ)


class TestSGFreshness:
    def test_sg_level_fresh_when_same_trading_day(self):
        trading_date = date(2026, 5, 19)  # Tuesday
        created = _pt_dt(trading_date, 6, 40)  # paste-time
        assert is_level_fresh_for_date("sg_vt", created, trading_date, "MES1!") is True

    def test_sg_level_stale_on_next_trading_day(self):
        # SG levels from Monday must NOT be fresh on Tuesday.
        trading_date = date(2026, 5, 19)  # Tuesday
        prior_day = date(2026, 5, 18)  # Monday
        created = _pt_dt(prior_day, 6, 40)
        assert is_level_fresh_for_date("sg_vt", created, trading_date, "MES1!") is False, (
            "SG must be strict same-trading-day; no prior-day grace like KDL"
        )

    def test_sg_level_stale_two_days_back(self):
        trading_date = date(2026, 5, 19)
        old = _pt_dt(trading_date - timedelta(days=2), 6, 40)
        assert is_level_fresh_for_date("sg_vt", old, trading_date, "MES1!") is False

    def test_all_sg_names_use_strict_rule(self):
        # Spot-check every sg_* in the registered SG source — none should get
        # KDL-style prior-day grace.
        trading_date = date(2026, 5, 19)
        prior_day = _pt_dt(date(2026, 5, 18), 6, 40)
        sg_names = LEVEL_SOURCES["SG"]
        assert len(sg_names) > 0, "SG source must be registered"
        for name in sg_names:
            assert is_level_fresh_for_date(name, prior_day, trading_date, "MES1!") is False, (
                f"{name} should NOT be fresh when created on prior trading day"
            )

    def test_kdl_still_gets_prior_day_grace(self):
        # Sanity check that our sg_* branch didn't break the KDL path.
        trading_date = date(2026, 5, 19)  # Tuesday
        prior_day = _pt_dt(date(2026, 5, 18), 14, 55)  # Mon 14:55 PT (RTH close)
        # KDL prior_rth_high is in PRIOR_DAY_LEVELS — fresh on next trading day.
        assert "prior_rth_high" in PRIOR_DAY_LEVELS
        assert is_level_fresh_for_date("prior_rth_high", prior_day, trading_date, "MES1!") is True


# ---------------------------------------------------------------------------
# TestSGRegistration — invariants over the constants files.
# ---------------------------------------------------------------------------


class TestSGRegistration:
    def test_sg_source_registered(self):
        assert "SG" in LEVEL_SOURCES, "SG must be a registered level source"
        assert len(LEVEL_SOURCES["SG"]) > 0

    def test_every_sg_level_has_display_name(self):
        sg_names = LEVEL_SOURCES["SG"]
        missing = [n for n in sg_names if n not in SG_DISPLAY_NAMES]
        assert not missing, f"Missing display names: {missing}"

    def test_every_sg_level_is_tier_classified(self):
        sg_names = set(LEVEL_SOURCES["SG"])
        classified = sg_names & ALL_TIERED_LEVELS
        unclassified = sg_names - classified
        assert not unclassified, f"sg_* names not in any tier: {unclassified}"

    def test_sg_tier_1_assignments(self):
        # Per user's tier assignments — the gamma-derived primary regime levels
        expected = {
            "sg_vt",
            "sg_pivot",
            "sg_implied_move_high",
            "sg_implied_move_low",
            "sg_call_wall",
            "sg_put_wall",
            "sg_zero_gamma",
        }
        actual = {n for n in expected if n in TIER_1_LEVELS}
        assert actual == expected, f"Expected Tier 1 SG levels {expected}, got {actual}"

    def test_sg_tier_2_assignments(self):
        expected = {"sg_combo_1", "sg_combo_2", "sg_large_gamma_1", "sg_large_gamma_2"}
        actual = {n for n in expected if n in TIER_2_LEVELS}
        assert actual == expected

    def test_sg_tier_3_assignments(self):
        expected = {"sg_combo_3", "sg_combo_4", "sg_large_gamma_3", "sg_large_gamma_4"}
        actual = {n for n in expected if n in TIER_3_LEVELS}
        assert actual == expected

    def test_sg_levels_not_in_prior_day_levels(self):
        # SG levels must NOT be in PRIOR_DAY_LEVELS. KDL prior-day levels are
        # generated EoD N for use on day N+1 — the LevelRepository fallback
        # clause that pulls PRIOR_DAY_LEVELS forward into N+1 is correct for
        # KDL but wrong for SG, which is paste-driven for day N only. If SG
        # were in this set, the Levels page would over-return SG rows for
        # the day AFTER they were sent.
        sg_names = LEVEL_SOURCES["SG"]
        leaked = [n for n in sg_names if n in PRIOR_DAY_LEVELS]
        assert not leaked, (
            f"SG levels in PRIOR_DAY_LEVELS would cause day-N+1 over-return: {leaked}"
        )


# ---------------------------------------------------------------------------
# TestSGRoutingViaSharedConstants — SG classifies as a context alert.
# ---------------------------------------------------------------------------


class TestSGRoutingViaSharedConstants:
    def test_is_context_alert_classifies_sg(self):
        # `is_context_alert` consults an inline trade-alert whitelist; SG isn't
        # on it, so SG must fall through to "context".
        assert is_context_alert(SG_SPX_MSG) is True

    def test_sg_in_shared_context_sources(self):
        # The shared constant drives webhook routing. Without this entry the
        # webhook would route SG to the wrong stream/handler.
        import sys
        from pathlib import Path

        shared_path = Path(__file__).resolve().parents[3].parent / "shared"
        if shared_path.is_dir():
            sys.path.insert(0, str(shared_path.parent))
            try:
                from shared.alert_constants import (
                    CONTEXT_ALERT_SOURCES,
                    get_alert_type,
                )
            finally:
                sys.path.pop(0)
            assert "SG" in CONTEXT_ALERT_SOURCES
            assert get_alert_type(SG_SPX_MSG) == "context"
        else:
            pytest.skip("apps/shared not on test path")


# ---------------------------------------------------------------------------
# TestSGTtsCoverage — every sg_* exposed by the parser has a TTS mapping AND
# a display name in the level_cross_subscriber, AND a corresponding pref key
# registered in TTS_DEFAULTS.
# ---------------------------------------------------------------------------


class TestSGTtsCoverage:
    def test_every_sg_level_has_tts_map_entry(self):
        from subscribers.level_cross_subscriber import LEVEL_TTS_MAP

        sg_names = LEVEL_SOURCES["SG"]
        missing = [n for n in sg_names if n not in LEVEL_TTS_MAP]
        assert not missing, f"Missing TTS map entries: {missing}"

    def test_every_sg_level_has_display_string(self):
        from subscribers.level_cross_subscriber import _LEVEL_DISPLAY

        sg_names = LEVEL_SOURCES["SG"]
        missing = [n for n in sg_names if n not in _LEVEL_DISPLAY]
        assert not missing, f"Missing _LEVEL_DISPLAY entries: {missing}"

    def test_every_sg_tts_key_is_registered(self):
        from services.tts_preferences import TTS_DEFAULTS
        from subscribers.level_cross_subscriber import LEVEL_TTS_MAP

        sg_names = LEVEL_SOURCES["SG"]
        assert len(sg_names) > 0
        for n in sg_names:
            pref_key = LEVEL_TTS_MAP[n]
            assert pref_key in TTS_DEFAULTS, (
                f"{n} maps to {pref_key} but no default registered in TTS_DEFAULTS"
            )
