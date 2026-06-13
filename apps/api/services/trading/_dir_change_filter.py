"""Direction-change closure resolution (asymmetric, per-source).

When a new trade-opening alert fires, `TradeService._create_trade` may close
prior opposing-direction trades on the same ticker before opening. Each of the
three trade-opening sources owns its own "close row" on its alert-type config
(`closes_<other>` booleans); a source ALWAYS closes its own opposing trades
(hardcoded here, not configurable).

Resolution:
  - `closeable_opposing_sources(source, alert_types)` → the set of opposing
    sources this opener may close (own source + checked others), or `None` for
    a manual/unknown opener meaning "close ALL opposing trades".
  - If the opener faces an opposing open trade whose source it may NOT close
    (`find_blocking_source` returns non-None), the open is SKIPPED — the
    higher-precedence position wins. The caller raises
    `DirectionChangeBlockedError`, recorded as `yielded_to_<source>`.

Defaults encode the signal-quality precedence LRCTAG > HTFPVTSWP > FVGREV (see
the alert-type configs in `schemas/trading_profiles.py`), but every flag is
independently backtest-sweepable.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Iterable, Optional

if TYPE_CHECKING:
    from schemas.trading_profiles import AlertTypesSettings

# The FVG family — FVGREV + FVGCBO are ONE single-directional book. An opening
# FVG trade ALWAYS closes any opposing-direction open FVG trade (own-source AND
# cross within the family); you're never long-FVG and short-FVG at once. This is
# a hardcoded invariant, NOT a sweepable flag. FVGCBO mirrors FVGREV's HTF-yield
# row exactly (it reads fvgrev's closes_* flags), so it owns no close-row config.
FVG_FAMILY: frozenset[str] = frozenset({"FVGREV", "FVGCBO"})

# The trade-opening sources. Used to decide whether an opposing open trade
# participates in the close-matrix at all (manual/unknown opposing trades
# neither block nor get closed by the matrix — they coexist, as before).
TRADE_OPENING_SOURCES: frozenset[str] = FVG_FAMILY | frozenset({"LRCTAG", "HTFPVTSWP", "EMATAG"})

# The HTF mean-reversion pair — grouped for source-dedup and (historically) the
# close-matrix. A descriptive grouping list, NOT a shared settings namespace.
HTF_MEAN_REVERSION_SOURCES: frozenset[str] = frozenset({"LRCTAG", "HTFPVTSWP"})

# Per-source exit_reason written to the closed trade when an opener closes it.
_DIR_CHANGE_REASON: dict[str, str] = {
    "FVGREV": "fvgrev_direction_change",
    "FVGCBO": "fvgcbo_direction_change",
    "LRCTAG": "lrctag_direction_change",
    "HTFPVTSWP": "htfpvtswp_direction_change",
    "EMATAG": "ematag_direction_change",
}


def closeable_opposing_sources(
    opening_source: Optional[str], alert_types: "AlertTypesSettings"
) -> Optional[frozenset[str]]:
    """Opposing-direction sources `opening_source` is permitted to close.

    Returns `None` for an unknown/manual opener → close ALL opposing trades
    (the legacy fallback, unaffected by the matrix). Otherwise returns the
    opener's own source plus whichever of the other two its close-row enables.
    """
    if opening_source in FVG_FAMILY:
        # FVGREV + FVGCBO are one book: an opener of either always closes BOTH
        # opposing FVG directions. HTF-yield row is FVGREV's (FVGCBO mirrors it).
        fvgrev = alert_types.fvgrev
        out = set(FVG_FAMILY)
        if fvgrev.closes_lrctag:
            out.add("LRCTAG")
        if fvgrev.closes_htfpvtswp:
            out.add("HTFPVTSWP")
        if fvgrev.closes_ematag:
            out.add("EMATAG")
        return frozenset(out)
    if opening_source == "EMATAG":
        ematag = alert_types.ematag
        out = {"EMATAG"}
        if ematag.closes_fvgrev:
            out |= FVG_FAMILY  # closing FVGREV closes the whole FVG book
        if ematag.closes_lrctag:
            out.add("LRCTAG")
        if ematag.closes_htfpvtswp:
            out.add("HTFPVTSWP")
        return frozenset(out)
    if opening_source == "LRCTAG":
        lrctag = alert_types.lrctag
        out = {"LRCTAG"}
        if lrctag.closes_fvgrev:
            out |= FVG_FAMILY  # closing FVGREV closes the whole FVG book
        if lrctag.closes_htfpvtswp:
            out.add("HTFPVTSWP")
        return frozenset(out)
    if opening_source == "HTFPVTSWP":
        htfpvtswp = alert_types.htfpvtswp
        out = {"HTFPVTSWP"}
        if htfpvtswp.closes_fvgrev:
            out |= FVG_FAMILY
        if htfpvtswp.closes_lrctag:
            out.add("LRCTAG")
        return frozenset(out)
    return None


def dir_change_exit_reason(opening_source: Optional[str]) -> str:
    """Exit-reason label stamped on a trade closed by this opener."""
    return _DIR_CHANGE_REASON.get(opening_source or "", "direction_change")


def find_blocking_source(
    closeable: Optional[frozenset[str]], opposing_sources: Iterable[Optional[str]]
) -> Optional[str]:
    """Return a trade-opening source the opener may NOT close (so the open must
    be skipped), or None if every opposing open trade is closeable.

    `closeable=None` (manual/unknown opener) never blocks. Opposing trades from
    non-trade-opening sources (manual entries) are ignored — they coexist.
    """
    if closeable is None:
        return None
    for src in opposing_sources:
        if src in TRADE_OPENING_SOURCES and src not in closeable:
            return src
    return None
