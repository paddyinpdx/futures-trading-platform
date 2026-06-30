"""Canonical trade-alert source set for the API container.

Mirrors ``TRADE_ALERT_SOURCES`` in ``apps/shared/alert_constants.py`` (the
webhook's copy), duplicated here because the API container's image does not
have ``apps/shared`` on its path (its Dockerfile only copies ``apps/api``).
Keep the two in sync when adding a source — a source present in the shared set
(so the webhook routes it to the trade stream) but missing here is silently
demoted to a proximity/level alert by the handler. That gap stranded FVGCBO in
``level_alerts`` for days.

``HEARTBEAT`` is deliberately excluded: it is a liveness ping handled by an
earlier branch, not a stored trade alert. Callers that also treat HEARTBEAT as
"not a context alert" (the parser) add it explicitly.
"""

TRADE_ALERT_SOURCES: frozenset[str] = frozenset(
    {
        "NWC",
        "FVGREV",
        "FVGCBO",
        "BBREV_CROSS",
        "BBREV_CROSS_SPX",
        "BBREV_DIV_SPX",
        "POCHVNTAG",
        "VMVTREV",
        "VMVTREG",
        "LRCTAG",
        "HTFPVTSWP",
        "ADZX",
        "EMATAG",
        "TRC",
    }
)

# Companion notification sources — routed to the trade stream (so the API trade
# consumer picks them up) and stored in trade_alerts for Alerts-page visibility,
# but DELIBERATELY NOT in TRADE_ALERT_SOURCES so they never publish
# TradeAlertStoredEvent and never reach the qualifier / trade-opening path.
# handle_trade_alert routes these to a dedicated TTS-only branch that stores
# with publish_event=False and fires TTS + push directly. Mirror of
# ``TTS_ONLY_DISPLAY_SOURCES`` in ``apps/shared/alert_constants.py`` (same
# rationale as the TRADE_ALERT_SOURCES duplication above).
#   WYCKSWP — wyckoff-spring-upthrust.pine spring/upthrust reversals (companion)
#   QM      — quasimodo.pine over-and-under reversals (companion)
TTS_ONLY_DISPLAY_SOURCES: frozenset[str] = frozenset(
    {
        "WYCKSWP",
        "QM",
    }
)

# Directional-overlay sources for the native confluence engine. NOT trade alerts
# and NOT levels — each carries a current bull/bear/none read that the engine folds
# into a confluence grade. Routed to the context (level) stream like other non-trade
# pipe sources; the context parser/handler store them in directional_states rather
# than the levels table. Mirror of the same set in apps/shared/alert_constants.py.
#   RSIDIR — adaptive-rsi.pine current RSI directional bias
#   TRCDIR — trend-regime-change.pine current regime bias
DIRECTIONAL_STATE_SOURCES: frozenset[str] = frozenset(
    {
        "RSIDIR",
        "TRCDIR",
    }
)
