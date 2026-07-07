"""
Unit tests for notifications_settings: waking↔quiet conversion, blob parse/merge,
the voice.yml importer, and the save round-trip (derives push_quiet_*). Uses an
in-memory fake SystemSettingsRepository — no DB.
"""

import json

import pytest

pytest.importorskip("pydantic", reason="pydantic required")

from schemas.notifications import EVENT_DEFAULTS, NotificationsConfig, WakingHours
from services.notifications_settings import (
    NOTIFICATIONS_CONFIG_KEY,
    _parse_blob,
    import_voice_yml_if_absent,
    load_notifications_config,
    quiet_to_waking,
    save_notifications_config,
    waking_to_quiet,
)


class FakeSettingsRepo:
    def __init__(self, initial=None):
        self.store = dict(initial or {})

    async def get(self, key, default=None):
        return self.store.get(key, default)

    async def get_bool(self, key, default=False):
        v = self.store.get(key, default)
        return bool(v)

    async def set(self, key, value):
        self.store[key] = value


def test_waking_quiet_are_inverses():
    wh = WakingHours(enabled=True, start="05:30", end="22:00")
    enabled, q_start, q_end = waking_to_quiet(wh)
    assert (enabled, q_start, q_end) == (True, "22:00", "05:30")
    back = quiet_to_waking(enabled, q_start, q_end)
    assert (back.start, back.end, back.enabled) == ("05:30", "22:00", True)


def test_parse_blob_fills_event_defaults():
    cfg = _parse_blob(
        {
            "events": {
                "trade_alerts.fvgrev": {"tts": False, "push": True, "push_priority": "critical"}
            }
        }
    )
    # Stored event overrides default; the rest are still present.
    assert cfg.events["trade_alerts.fvgrev"].tts is False
    assert cfg.events["trade_alerts.fvgrev"].push_priority == "critical"
    assert "lifecycle.opens" in cfg.events
    assert len(cfg.events) == len(EVENT_DEFAULTS)


def test_custom_rule_strips_legacy_tts_push_keys():
    # Blobs saved before scheduled messages became TTS-only carry tts/push/push_priority.
    # The mode=before strip validator must drop them so extra="forbid" doesn't 422 the
    # whole blob (which would silently reset every custom rule to defaults).
    cfg = _parse_blob(
        {
            "custom_rules": [
                {
                    "id": "abc",
                    "name": "Open",
                    "message": "Market open",
                    "tts": True,
                    "push": True,
                    "push_priority": "critical",
                    "condition": {"type": "time_of_day", "time": "06:30"},
                }
            ]
        }
    )
    assert len(cfg.custom_rules) == 1
    assert cfg.custom_rules[0].message == "Market open"
    assert not hasattr(cfg.custom_rules[0], "push")


def test_random_messages_parse_and_persist():
    cfg = _parse_blob(
        {
            "random_messages": [
                {"id": "r1", "name": "Hydrate", "message": "Drink water", "qty_per_session": 3}
            ]
        }
    )
    assert cfg.random_messages[0].qty_per_session == 3
    assert cfg.random_messages[0].enabled is True


@pytest.mark.asyncio
async def test_save_persists_random_messages():
    repo = FakeSettingsRepo()
    cfg = NotificationsConfig(
        random_messages=[
            {"id": "r1", "name": "Hydrate", "message": "Drink water", "qty_per_session": 2}
        ]
    )
    await save_notifications_config(repo, cfg)
    assert repo.store[NOTIFICATIONS_CONFIG_KEY]["random_messages"][0]["qty_per_session"] == 2


@pytest.mark.asyncio
async def test_save_persists_all_non_waking_fields_round_trip():
    # Regression: save used an include={} allow-list that dropped every field added
    # after the original four (all level_cross_* settings, phonetics, candle narrative),
    # so e.g. the "Include prices in TTS" toggle reset to default on the next load.
    repo = FakeSettingsRepo()
    cfg = NotificationsConfig(
        level_cross_include_price_in_tts=True,
        level_cross_within_pts=12.5,
        phonetics={"FVGREV": "eff vee gee rev"},
        candle_narrative_min_tf="1h",
    )
    await save_notifications_config(repo, cfg)
    loaded = await load_notifications_config(repo)
    assert loaded.level_cross_include_price_in_tts is True
    assert loaded.level_cross_within_pts == 12.5
    assert loaded.phonetics["FVGREV"] == "eff vee gee rev"
    assert loaded.candle_narrative_min_tf == "1h"


def test_parse_blob_accepts_json_string_and_bad_input():
    cfg = _parse_blob(json.dumps({"voices": {"scheduled": "Joey"}}))
    assert cfg.voices["scheduled"] == "Joey"
    # Garbage → defaults, never raises.
    assert _parse_blob("not json").voices["scheduled"] == "Ruth"
    assert _parse_blob(None).voices["bearish"] == "Matthew"


@pytest.mark.asyncio
async def test_save_derives_quiet_window_and_persists_blob():
    repo = FakeSettingsRepo()
    cfg = NotificationsConfig(waking_hours=WakingHours(enabled=True, start="06:00", end="21:00"))
    enabled, q_start, q_end = await save_notifications_config(repo, cfg)
    assert (enabled, q_start, q_end) == (True, "21:00", "06:00")
    assert repo.store["push_quiet_start"] == "21:00"
    assert repo.store["push_quiet_end"] == "06:00"
    # Blob persisted without waking_hours (that lives in push_quiet_*).
    assert "waking_hours" not in repo.store[NOTIFICATIONS_CONFIG_KEY]
    assert "events" in repo.store[NOTIFICATIONS_CONFIG_KEY]


@pytest.mark.asyncio
async def test_load_reconstructs_waking_hours_from_quiet():
    repo = FakeSettingsRepo(
        {
            "push_quiet_downgrade_enabled": True,
            "push_quiet_start": "22:30",
            "push_quiet_end": "05:00",
        }
    )
    cfg = await load_notifications_config(repo)
    assert cfg.waking_hours.start == "05:00"
    assert cfg.waking_hours.end == "22:30"


@pytest.mark.asyncio
async def test_importer_seeds_once_then_noops():
    repo = FakeSettingsRepo()
    voice_cfg = {
        "voices": {"scheduled": "Kendra", "bearish": "Matthew"},
        "announcements": [
            {"time": "06:30", "message": "Market open", "days": ["mon"], "skip_holidays": True},
            {"message": "no time — skipped"},
        ],
    }
    await import_voice_yml_if_absent(repo, voice_cfg)
    blob = repo.store[NOTIFICATIONS_CONFIG_KEY]
    assert blob["voices"]["scheduled"] == "Kendra"
    assert len(blob["custom_rules"]) == 1  # the timeless item is dropped
    assert blob["custom_rules"][0]["message"] == "Market open"

    # Second run must not clobber operator edits.
    repo.store[NOTIFICATIONS_CONFIG_KEY]["custom_rules"] = []
    await import_voice_yml_if_absent(repo, voice_cfg)
    assert repo.store[NOTIFICATIONS_CONFIG_KEY]["custom_rules"] == []
