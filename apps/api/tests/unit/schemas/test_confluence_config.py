"""
Unit tests for the ConfluenceConfig schema — the per-level weights model and the stored-shape
migrator (old flat booleans → per-group {weights}; the retired `disabled_levels` list folds into
weight 0; removed top-level and per-group `enabled` switches are stripped, not rejected).
"""

import pytest

pytest.importorskip("pydantic", reason="pydantic required")

from pydantic import ValidationError

from constants.levels import all_confluence_sources
from schemas.confluence import ConfluenceConfig, LevelSourceConfig


def test_default_sources_cover_every_registry_source():
    cfg = ConfluenceConfig()
    assert set(cfg.sources) == set(all_confluence_sources())
    # No overrides by default — every level rides its registry default weight.
    assert all(g.weights == {} for g in cfg.sources.values())


def test_computed_sources_present_by_default():
    cfg = ConfluenceConfig()
    assert "IMA" in cfg.sources
    assert "FVG" in cfg.sources
    assert all_confluence_sources()["IMA"] == ["1m200SMA", "5m8EMA", "5m21EMA"]
    assert all_confluence_sources()["FVG"] == ["supply", "demand"]


def test_backfills_new_source_for_old_stored_blob():
    # An old config that predates the IMA/FVG groups must still gain them on load.
    cfg = ConfluenceConfig(sources={"KDL": {"weights": {}}})
    assert "IMA" in cfg.sources
    assert "FVG" in cfg.sources


def test_migrates_old_flat_sources_shape():
    # Legacy top-level `enabled`, `push_mode`, and per-source booleans must all be absorbed
    # without a 422; every migrated group is simply present with an empty weights map.
    old = {
        "enabled": True,  # removed master switch must not 422
        "push_mode": "before",  # removed key must not 422
        "sources": {"vpl": True, "kdl": False, "ma": True, "rvw": True, "2dvw": False},
    }
    cfg = ConfluenceConfig(**old)
    for src in ("VPL", "KDL", "MA", "RVW", "2DVW"):
        assert src in cfg.sources
    assert all(g.weights == {} for g in cfg.sources.values())


def test_stored_disabled_levels_fold_into_weight_zero():
    # The retired per-group enable is stripped; disabled_levels become weight 0.
    cfg = ConfluenceConfig(sources={"KDL": {"enabled": False, "disabled_levels": ["on_high"]}})
    assert cfg.sources["KDL"].weights["on_high"] == 0.0
    assert not hasattr(cfg.sources["KDL"], "disabled_levels")


def test_disabled_levels_does_not_clobber_explicit_weight():
    # An explicit weight wins over the disabled_levels→0 fold (setdefault semantics).
    cfg = ConfluenceConfig(
        sources={"KDL": {"disabled_levels": ["on_high"], "weights": {"on_high": 1.5}}}
    )
    assert cfg.sources["KDL"].weights["on_high"] == 1.5


def test_new_shape_roundtrips_with_weights():
    cfg = ConfluenceConfig(
        sources={"KDL": LevelSourceConfig(weights={"on_high": 0.0, "on_low": 1.25})}
    )
    reloaded = ConfluenceConfig(**cfg.model_dump())
    assert reloaded.sources["KDL"].weights == {"on_high": 0.0, "on_low": 1.25}


def test_unknown_level_source_field_is_rejected():
    with pytest.raises(ValidationError):
        LevelSourceConfig(weights={}, bogus=1)


def test_rvw_slope_defaults_pegged_to_chart_dot():
    cfg = ConfluenceConfig()
    assert cfg.rvw_slope_lookback_min == 15.0  # ≈ the indicator's 3-bar 5m dot
    assert cfg.rvw_slope_deadband_pts == 1.0  # ≈ its neutral threshold (MNQ)
    assert cfg.rvw_slope_scale_pts == 8.0


def test_old_blob_without_rvw_slope_fields_loads_with_defaults():
    # A stored config predating the rvw_slope_* fields must load (missing keys → defaults),
    # not 422 under extra="forbid".
    cfg = ConfluenceConfig(sources={"KDL": {"weights": {}}}, slope_scale_pts=2.0)
    assert cfg.rvw_slope_lookback_min == 15.0
    assert cfg.rvw_slope_scale_pts == 8.0
