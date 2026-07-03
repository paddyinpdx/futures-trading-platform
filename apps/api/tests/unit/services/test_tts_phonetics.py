"""Unit tests for config-driven TTS phonetics: defaults, letter spell-out of unlisted
acronyms, and merge-over-defaults from the Notifications config."""

import services.notification_preferences as npmod
from schemas.notifications import NotificationsConfig
from services.tts_service import normalize_for_speech


def test_defaults_when_no_config(monkeypatch):
    monkeypatch.setattr(npmod, "_instance", None)  # no prefs singleton → defaults only
    assert normalize_for_speech("VWAP") == "vee wap"
    assert normalize_for_speech("hello close") == "hello cloze"
    assert normalize_for_speech("POC") == "P O C"
    assert normalize_for_speech("HVN") == "high volume node"
    assert normalize_for_speech("LVN") == "low volume node"
    # The composite level-cross phrase reads naturally (HVN respelled in context).
    assert (
        normalize_for_speech("the 20 session globex composite HVN 1")
        == "the 20 session globex composite high volume node 1"
    )
    # An acronym absent from the map is spelled out letter-by-letter.
    assert normalize_for_speech("FVGREV") == "F V G R E V"


def test_config_overrides_merge_over_defaults(monkeypatch):
    prefs = npmod.NotificationPreferences(get_db_pool=lambda: None)
    prefs._cache = NotificationsConfig(
        phonetics={"VWAP": "V WAP CUSTOM", "CONF": "confluence"},
        word_phonetics={"close": "klohz", "gap": "gapp"},
    )
    monkeypatch.setattr(npmod, "_instance", prefs)

    assert normalize_for_speech("VWAP") == "V WAP CUSTOM"  # override wins
    assert normalize_for_speech("CONF") == "confluence"  # new acronym added
    assert normalize_for_speech("POC") == "P O C"  # untouched default still present
    assert normalize_for_speech("close the gap") == "klohz the gapp"  # word override + add


def test_double_quotes_spoken_as_quote_end_quote(monkeypatch):
    monkeypatch.setattr(npmod, "_instance", None)
    # Commas fence the span so Polly pauses around it.
    assert normalize_for_speech('watch the "big level"') == "watch the, quote big level end quote"
    assert (
        normalize_for_speech('tap the "big level" then fade')
        == "tap the, quote big level end quote, then fade"
    )
    # Multiple quoted spans in one message.
    assert (
        normalize_for_speech('the "high" then the "low"')
        == "the, quote high end quote, then the, quote low end quote"
    )
    # A lone unmatched quote is left as-is (Polly speaks it silently anyway).
    assert normalize_for_speech('a lone " mark') == 'a lone " mark'
    # Single quotes / apostrophes are untouched.
    assert normalize_for_speech("don't touch it") == "don't touch it"
