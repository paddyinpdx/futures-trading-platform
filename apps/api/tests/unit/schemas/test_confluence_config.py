"""
Unit tests for the ConfluenceConfig schema — the per-level sources model and the
stored-shape migrator (old flat booleans → per-group {enabled, disabled_levels}).
"""

import pytest

pytest.importorskip("pydantic", reason="pydantic required")

from pydantic import ValidationError

from constants.levels import all_confluence_sources
from schemas.confluence import ConfluenceConfig, LevelSourceConfig


def test_default_sources_cover_every_registry_source_all_enabled():
    cfg = ConfluenceConfig()
    assert set(cfg.sources) == set(all_confluence_sources())
    assert all(g.enabled and g.disabled_levels == [] for g in cfg.sources.values())


def test_computed_ima_source_present_and_enabled_by_default():
    cfg = ConfluenceConfig()
    assert cfg.sources["IMA"].enabled is True
    assert all_confluence_sources()["IMA"] == ["1m200SMA", "5m21EMA"]


def test_backfills_new_source_enabled_for_old_stored_blob():
    # An old config that predates the IMA group must still gain it (enabled) on load.
    cfg = ConfluenceConfig(sources={"KDL": {"enabled": True, "disabled_levels": []}})
    assert cfg.sources["IMA"].enabled is True


def test_migrates_old_flat_sources_shape():
    old = {
        "enabled": True,
        "push_mode": "before",  # removed key must not 422
        "sources": {"vpl": True, "kdl": False, "ma": True, "rvw": True, "2dvw": False},
    }
    cfg = ConfluenceConfig(**old)
    assert cfg.sources["VPL"].enabled is True
    assert cfg.sources["KDL"].enabled is False
    assert cfg.sources["2DVW"].enabled is False
    assert all(g.disabled_levels == [] for g in cfg.sources.values())


def test_new_shape_roundtrips_with_disabled_levels():
    cfg = ConfluenceConfig(
        sources={"KDL": LevelSourceConfig(enabled=True, disabled_levels=["on_high", "on_low"])}
    )
    reloaded = ConfluenceConfig(**cfg.model_dump())
    assert reloaded.sources["KDL"].disabled_levels == ["on_high", "on_low"]


def test_unknown_level_source_field_is_rejected():
    with pytest.raises(ValidationError):
        LevelSourceConfig(enabled=True, disabled_levels=[], bogus=1)
