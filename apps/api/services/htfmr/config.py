"""HTFMR config resolution helpers.

Maps origin source codes (LRCTAG, HTFPVTSWP) to the per-source config
block on HTFMRSettings.

HTFMR is the umbrella term for the mechanism — it is NOT an alert source.
Trade rows opened via HTFMR preserve `source = LRCTAG | HTFPVTSWP`; the
HTFMR-specific bracket geometry rides on `metadata.htfmr` instead.
"""

from __future__ import annotations

from typing import Literal, Optional

from schemas.trading_profiles import HTFMRSettings, HTFMRSourceSettings

# Origin sources whose 1H alerts spawn HTFMR pending setups. The HTFMR
# direction-change closure and source-dedup gates span this set.
HTFMR_SOURCES: frozenset[str] = frozenset({"LRCTAG", "HTFPVTSWP"})

OriginSource = Literal["LRCTAG", "HTFPVTSWP"]


def htfmr_source_settings_for(
    htfmr: HTFMRSettings, origin_source: str
) -> Optional[HTFMRSourceSettings]:
    """Return the per-source config block for an origin alert source.

    Returns None if the origin source isn't a recognised HTFMR origin.
    """
    if origin_source == "LRCTAG":
        return htfmr.sources.lrctag
    if origin_source == "HTFPVTSWP":
        return htfmr.sources.htfpvtswp
    return None
