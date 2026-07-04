"""Indicator heartbeat registry — single source of truth for the Alerts Data
health widget, shared by the alert handlers (any-alert liveness) and the
/check-indicators-health endpoint.

Two facts per indicator:
  - which (ticker, chart TF) it is expected to run on, and when its daily
    HEARTBEAT ping arrives (EXPECTED_INDICATORS), and
  - which alert sources attribute to it (SOURCE_TO_INDICATOR).

Any alert from a mapped source counts as a liveness ping for its indicator —
not just the daily HEARTBEAT — but only when it arrives on the registered
chart TF (the handler enforces the gate). This catches a paused/expired daily
ping while the indicator is plainly still firing, without letting an alert on
the wrong chart TF mask a dead indicator.

Keep in sync with the emit_heartbeat() calls and alert() source strings in the
indicator .pine files. Scope is the indicators surfaced on the Alerts Data
widget; context-only level indicators (KDL/MA/RVW/2DVW) are tracked by the
separate Levels Data check and intentionally excluded here.
"""

# (indicator_name, ticker, expected_tf, expected_fire_time_pt)
#
# expected_tf is TradingView's raw resolution string ("1", "5", "15", "30",
# "60", "240", "D", ...). expected_fire_time_pt is "HH:MM" of the daily
# heartbeat arrival in PT — the staleness anchor, so it MUST be when the
# heartbeat is actually due, not when an active indicator happens to first
# refresh via an alert. utils.emit_heartbeat() fires on the confirmed bar that
# opens at 06:30 PT (the first RTH bar), so wall-clock arrival is purely a
# function of chart TF: 1m → 06:31, 5m → 06:35, 15m → 06:45, 1H → 07:00. An
# anchor set earlier than this (the old 06:01/06:05 values, observed from the
# first alert of quiet indicators) creates a false-stale window between
# anchor+grace and the real 06:31/06:35 arrival.
EXPECTED_INDICATORS: list[tuple[str, str, str | None, str]] = [
    ("PB_NOTEWORTHY_CANDLES", "MNQ", "5", "06:35"),
    ("PB_FVG", "MNQ", "5", "06:35"),
    # LRC deploys on a 5m chart (determinism rebuild — channel + native EMA-2/2
    # kernel run on chart-aggregated CLOSED source bars, zero request.security).
    # Heartbeat emits timeframe.period = "5"; fire time matches the 5m indicators.
    ("PB_LRC", "MNQ", "5", "06:35"),
    # HTFPVTSWP reversals confirm in pivot-reversal.pine, now on a 5m chart
    # (determinism rebuild — pivots + native kernel on chart-aggregated bars).
    # Heartbeat emits timeframe.period = "5". pivot-tracker.pine kept the
    # structural visuals but is alert-less, so it is intentionally not tracked here.
    ("PB_PIVOT_REVERSAL", "MNQ", "5", "06:35"),
    ("PB_SPX_0DTE_REV", "SPX", "5", "06:35"),
    # PB Weighted AD — zero-line cross alerts (informational). Ticker-agnostic
    # values (computed from sector ETFs), but pinned to SPX 5m (host chart) so
    # the liveness gate has a concrete (ticker, TF) to match. Zero-crosses aren't
    # daily, so the daily HEARTBEAT (06:30 PT bar, confirms ~06:35) is the floor.
    ("PB_WEIGHTED_AD", "SPX", "5", "06:35"),
    # PB Trend Regime Change — 1m-200-SMA regime flip on a 5m chart.
    # emit_heartbeat("PB_TREND_REGIME_CHANGE") fires on the 06:30 PT bar (5m → 06:35).
    ("PB_TREND_REGIME_CHANGE", "MNQ", "5", "06:35"),
    # PB Wyckoff Spring/Upthrust — one 5m-hosted instance emits chart-native 5m +
    # all HTF (15m/30m/1H/4H via request.security) alerts plus this heartbeat, so
    # a SINGLE source covers every TF. emit_heartbeat fires on the 06:30 PT bar.
    ("PB_WYCKOFF_SPRING_UPTHRUST", "MNQ", "5", "06:35"),
    # PB Quasimodo — a chart-native Classic-QM detector run on a 15m chart (no
    # multi-TF). Heartbeat emits timeframe.period = "15"; the 06:30 PT bar confirms
    # at 06:45.
    ("PB_QUASIMODO", "MNQ", "15", "06:45"),
    # PB Pivot Tracker — 3HL/3LH successive-pivot runs on a 5m chart (multi-TF via
    # request.security). emit_heartbeat("PB_PIVOT_TRACKER") fires on the 06:30 PT
    # bar (5m → 06:35). Distinct from PB_PIVOT_REVERSAL (pivot-reversal.pine).
    ("PB_PIVOT_TRACKER", "MNQ", "5", "06:35"),
]

# Alert source -> heartbeat indicator. Derived from each .pine file's alert()
# source strings paired with its emit_heartbeat("PB_…") name.
SOURCE_TO_INDICATOR: dict[str, str] = {
    "NWC": "PB_NOTEWORTHY_CANDLES",
    "FVGNEW": "PB_FVG",
    "FVGFILL": "PB_FVG",
    "FVGREV": "PB_FVG",
    "FVGCBO": "PB_FVG",
    "LRCTAG": "PB_LRC",
    "HTFPVTSWP": "PB_PIVOT_REVERSAL",
    "SPX_0DTE_REV_CROSS": "PB_SPX_0DTE_REV",
    "SPX_0DTE_REV_DIV": "PB_SPX_0DTE_REV",
    "ADZX": "PB_WEIGHTED_AD",
    "TRC": "PB_TREND_REGIME_CHANGE",
    "WYCKSWP": "PB_WYCKOFF_SPRING_UPTHRUST",
    "QM": "PB_QUASIMODO",
    "3HL": "PB_PIVOT_TRACKER",
    "3LH": "PB_PIVOT_TRACKER",
    "HREV": "PB_PIVOT_TRACKER",
}

# indicator_name -> (expected_ticker, expected_tf)
INDICATOR_REGISTRY: dict[str, tuple[str, str | None]] = {
    name: (ticker, expected_tf) for name, ticker, expected_tf, _ in EXPECTED_INDICATORS
}

# chartTfLabel form (emitted by fvg/lrc/pivot) -> timeframe.period form (emitted
# by the daily heartbeat and the rest). The registry stores the period form.
_TF_LABEL_TO_PERIOD: dict[str, str] = {
    "1m": "1",
    "3m": "3",
    "5m": "5",
    "15m": "15",
    "30m": "30",
    "1H": "60",
    "2H": "120",
    "4H": "240",
    "1D": "D",
}


def normalize_chart_tf(raw: str | None) -> str | None:
    """Normalize a chart-TF token to TradingView's resolution string.

    Accepts both the bare ``timeframe.period`` form ("1"/"5"/"60") and the
    ``chartTfLabel`` form ("1m"/"1H"); passes unknown values through unchanged.
    """
    if not raw:
        return None
    token = raw.strip()
    if not token:
        return None
    return _TF_LABEL_TO_PERIOD.get(token, token)
