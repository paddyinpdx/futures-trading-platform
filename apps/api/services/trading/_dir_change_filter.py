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

# The three trade-opening sources. Used to decide whether an opposing open
# trade participates in the close-matrix at all (manual/unknown opposing trades
# neither block nor get closed by the matrix — they coexist, as before).
TRADE_OPENING_SOURCES: frozenset[str] = frozenset({"FVGREV", "LRCTAG", "HTFPVTSWP"})

# The HTF mean-reversion pair — grouped for source-dedup and (historically) the
# close-matrix. A descriptive grouping list, NOT a shared settings namespace.
HTF_MEAN_REVERSION_SOURCES: frozenset[str] = frozenset({"LRCTAG", "HTFPVTSWP"})

# Per-source exit_reason written to the closed trade when an opener closes it.
_DIR_CHANGE_REASON: dict[str, str] = {
    "FVGREV": "fvgrev_direction_change",
    "LRCTAG": "lrctag_direction_change",
    "HTFPVTSWP": "htfpvtswp_direction_change",
}


def closeable_opposing_sources(
    opening_source: Optional[str], alert_types: "AlertTypesSettings"
) -> Optional[frozenset[str]]:
    """Opposing-direction sources `opening_source` is permitted to close.

    Returns `None` for an unknown/manual opener → close ALL opposing trades
    (the legacy fallback, unaffected by the matrix). Otherwise returns the
    opener's own source plus whichever of the other two its close-row enables.
    """
    if opening_source == "FVGREV":
        fvgrev = alert_types.fvgrev
        out = {"FVGREV"}
        if fvgrev.closes_lrctag:
            out.add("LRCTAG")
        if fvgrev.closes_htfpvtswp:
            out.add("HTFPVTSWP")
        return frozenset(out)
    if opening_source == "LRCTAG":
        lrctag = alert_types.lrctag
        out = {"LRCTAG"}
        if lrctag.closes_fvgrev:
            out.add("FVGREV")
        if lrctag.closes_htfpvtswp:
            out.add("HTFPVTSWP")
        return frozenset(out)
    if opening_source == "HTFPVTSWP":
        htfpvtswp = alert_types.htfpvtswp
        out = {"HTFPVTSWP"}
        if htfpvtswp.closes_fvgrev:
            out.add("FVGREV")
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
