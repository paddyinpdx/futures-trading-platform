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
        "PWR",
        "PIN",
        "VREV",
        "E",
        "FVGREV",
        "FVGCBO",
        "BBREV_CROSS",
        "BBREV_CROSS_SPX",
        "BBREV_DIV_SPX",
        "U5",
        "U15",
        "U30",
        "VIX_SMT",
        "POCHVNTAG",
        "VMVTREV",
        "VMVTREG",
        "SMCREV",
        "LRCTAG",
        "HTFPVTSWP",
        "ADZX",
    }
)
