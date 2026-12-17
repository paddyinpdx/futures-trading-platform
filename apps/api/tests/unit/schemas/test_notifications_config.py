"""
Unit tests for the NotificationsConfig schema + its helpers, and the ConfluenceConfig
push_mode removal (old-shape configs must not 422). No DB / I/O.
"""

import pytest

pytest.importorskip("pydantic", reason="pydantic required")

from pydantic import ValidationError

from schemas.confluence import ConfluenceConfig
from schemas.notifications import (
    EVENT_DEFAULTS,
    LEVEL_CROSS_MAP,
    SPECIAL_LEVEL_CROSS_NAMES,
    NotificationsConfig,
    channel_for,
    default_notifications_config,
    event_for_source,
    resolve_priority,
)


def test_priority_resolution():
    assert resolve_priority("waking") == (1, False)
    assert resolve_priority("all_hours") == (1, True)
    assert resolve_priority("critical") == (2, False)


def test_channel_policy():
    # Lifecycle position events → trades app; everything else → alerts.
    assert channel_for("lifecycle.opens") == "trades"
    assert channel_for("lifecycle.closes") == "trades"
    assert channel_for("lifecycle.dir_bias_block") == "trades"
    assert channel_for("lifecycle.approval") == "alerts"
    assert channel_for("trade_alerts.fvgrev") == "alerts"
    assert channel_for("market.gaps") == "alerts"
    assert channel_for("level_cross.poc") == "alerts"


def test_event_for_source_lowercases():
    assert event_for_source("FVGREV") == "trade_alerts.fvgrev"
    assert event_for_source("CONF") == "trade_alerts.conf"
    assert event_for_source("HREV") == "trade_alerts.hrev"


def test_defaults_preserve_behavior():
    cfg = default_notifications_config()
    # trade-alert (incl. native_alerts scenario + 7 per-TF range-bias flip toggles + 4
    # per-HTF range-bias align toggles + 2 value-area tag toggles) + lifecycle + market +
    # 40 level-cross events (9 KDL/VPL + 21 MA/VWAP + 8 VPL session/prior/HVN-LVN + 2
    # indicator EMA cross/tag).
    assert len(cfg.events) == len(EVENT_DEFAULTS) == 81
    # NWC + WYCKSWP default to TTS + push; the indicator only stamps a push token on
    # the higher timeframes (NWC ≥15m, WYCKSWP ≥1H), so the toggle being on doesn't
    # push the lower-TF formations.
    assert cfg.events["trade_alerts.wyckswp"].tts is True
    assert cfg.events["trade_alerts.wyckswp"].push is True
    assert cfg.events["trade_alerts.nwc"].push is True
    # CONF defaults to TTS-only (old push_mode default was Off).
    assert cfg.events["trade_alerts.conf"].push is False
    # Retired VMVTREG is silent.
    assert cfg.events["trade_alerts.vmvtreg"].tts is False
    # Level crosses default fully off (operator opts in).
    for eid in LEVEL_CROSS_MAP:
        assert cfg.events[eid].tts is False
        assert cfg.events[eid].push is False


def test_level_cross_map_covers_all_level_events():
    for eid in LEVEL_CROSS_MAP:
        assert eid in EVENT_DEFAULTS
    assert LEVEL_CROSS_MAP["level_cross.poc"] == ("VPL", "c_poc")
    assert LEVEL_CROSS_MAP["level_cross.prior_rth_high"] == ("KDL", "prior_rth_high")


def test_extra_keys_rejected():
    with pytest.raises(ValidationError):
        NotificationsConfig.model_validate({"nope": 1})


def test_confluence_config_strips_removed_keys():
    # A stored confluence_config from before the various seam changes still carries the removed
    # push_mode / enabled / slope_max_factor; extra="forbid" would 422 without the strip validator.
    cc = ConfluenceConfig.model_validate(
        {"enabled": True, "ticker": "MNQ", "push_mode": "P2", "slope_max_factor": 2.0}
    )
    assert cc.ticker == "MNQ"
    assert not hasattr(cc, "push_mode")
    assert not hasattr(cc, "enabled")
    assert not hasattr(cc, "slope_max_factor")


def test_special_level_cross_names_are_real_levels():
    """Each special name must be the levels.name half of a real LEVEL_CROSS_MAP entry,
    or the subscriber would gate a level nothing ever emits."""
    mapped = {name for _source, name in LEVEL_CROSS_MAP.values()}
    assert SPECIAL_LEVEL_CROSS_NAMES <= mapped
    assert SPECIAL_LEVEL_CROSS_NAMES == {"settlement", "p_poc"}


def test_special_level_cross_defaults():
    cfg = NotificationsConfig()
    assert cfg.level_cross_special_within_mnq_pts == 5.0
    assert cfg.level_cross_special_within_mes_pts == 1.0
    assert cfg.level_cross_special_start == "15:00"
    assert cfg.level_cross_special_end == "22:00"
    assert cfg.level_cross_special_cooldown_min == 60.0


def test_old_blob_without_special_keys_still_validates():
    """Prod's stored notifications_config predates these keys; extra=forbid must not
    trip and the defaults must fill in."""
    cfg = NotificationsConfig.model_validate(
        {"level_cross_within_pts": 20.0, "level_cross_min_confluence": 3}
    )
    assert cfg.level_cross_special_cooldown_min == 60.0


@pytest.mark.parametrize("bad", ["1500", "25:00", "15:60", "3pm", ""])
def test_special_window_rejects_malformed_time(bad):
    """A bad HH:MM must 422 at the schema, not raise inside the detector's broad except
    (which would silently kill every level-cross announcement)."""
    with pytest.raises(ValidationError):
        NotificationsConfig.model_validate({"level_cross_special_start": bad})
