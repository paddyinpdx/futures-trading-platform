"""Default TTS pronunciation overrides — the seed maps the Notifications tab lets the
operator extend/override (merge-over-defaults). Kept here (not in tts_service) so the
schema/API can surface the defaults to the UI without importing the TTS service.

Consumed by tts_service.normalize_for_speech via the cached NotificationPreferences:
the effective maps are ``{**DEFAULT_*, **config.*}`` — user entries win, and any acronym
absent from the merged acronym map is spelled out letter-by-letter by the normalizer.
"""

# Acronym -> spoken form. An entry overrides the default letter-by-letter spell-out
# with a phonetic respell ("vee wap"), a forced spell-out ("P O C"), or a phrase.
DEFAULT_ACRONYM_PHONETICS: dict[str, str] = {
    "VWAP": "vee wap",
    "POC": "P O C",
    "EMA": "E M A",
    "SMA": "S M A",
    "DZ": "Demand Zone",
    "SZ": "Supply Zone",
    "VAH": "Value Area High",
    "VAL": "Value Area Low",
    "HVN": "high volume node",
    "LVN": "low volume node",
    "ONH": "Overnight High",
    "ONL": "Overnight Low",
    "HOD": "High of Day",
    "LOD": "Low of Day",
    "ATH": "All-Time High",
    "ATL": "All-Time Low",
    "HTFPVTSWP": "High Time Frame Pivot Sweep",
    "LRCTAG": "Linear Regression Channel Tag",
}

# Whole-word -> spoken form (case-insensitive, word-boundary). Fixes Polly
# mispronunciations that aren't acronyms (e.g. "close" → the verb /kloʊz/).
DEFAULT_WORD_PHONETICS: dict[str, str] = {
    "close": "cloze",
}
