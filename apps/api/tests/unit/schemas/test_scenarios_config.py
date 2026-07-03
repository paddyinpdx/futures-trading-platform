"""
Unit tests for the ScenariosConfig schema — defaults, validation, and round-trip.
"""

import pytest

pytest.importorskip("pydantic", reason="pydantic required")

from pydantic import ValidationError

from schemas.scenarios import (
    PriorRthFailedBreakoutConfig,
    ScenariosConfig,
    default_scenarios_config,
)


def test_defaults_are_both_ticker_both_level():
    cfg = default_scenarios_config()
    prthfb = cfg.prior_rth_failed_breakout
    assert prthfb.ticker == "both"
    assert prthfb.rth_level == "both"
    assert prthfb.takeout_mode == "wick"
    assert prthfb.min_hold_bars == 1
    assert prthfb.min_move_mes_pts == 25.0
    assert prthfb.min_move_mnq_pts == 100.0
    assert prthfb.run_start_pt == "05:30"
    assert prthfb.split_pt == "08:00"


def test_round_trip_dump_and_validate():
    cfg = ScenariosConfig(
        prior_rth_failed_breakout=PriorRthFailedBreakoutConfig(
            ticker="MNQ", rth_level="high", min_move_mnq_pts=120.0
        )
    )
    again = ScenariosConfig.model_validate(cfg.model_dump(by_alias=True))
    assert again.prior_rth_failed_breakout.ticker == "MNQ"
    assert again.prior_rth_failed_breakout.rth_level == "high"
    assert again.prior_rth_failed_breakout.min_move_mnq_pts == 120.0


def test_stored_enabled_is_dropped_not_422():
    # The removed master enable must be stripped from old blobs, not rejected.
    cfg = ScenariosConfig.model_validate({"prior_rth_failed_breakout": {"enabled": False}})
    assert not hasattr(cfg.prior_rth_failed_breakout, "enabled")
    assert cfg.prior_rth_failed_breakout.ticker == "both"


def test_bad_ticker_rejected():
    with pytest.raises(ValidationError):
        PriorRthFailedBreakoutConfig(ticker="ES")


def test_bad_time_rejected():
    with pytest.raises(ValidationError):
        PriorRthFailedBreakoutConfig(split_pt="25:00")
    with pytest.raises(ValidationError):
        PriorRthFailedBreakoutConfig(run_start_pt="530")


def test_extra_key_forbidden():
    with pytest.raises(ValidationError):
        PriorRthFailedBreakoutConfig(bogus=1)


def test_non_positive_min_move_rejected():
    with pytest.raises(ValidationError):
        PriorRthFailedBreakoutConfig(min_move_mes_pts=0)


def test_empty_object_uses_all_defaults():
    cfg = ScenariosConfig.model_validate({})
    assert cfg.prior_rth_failed_breakout.ticker == "both"
