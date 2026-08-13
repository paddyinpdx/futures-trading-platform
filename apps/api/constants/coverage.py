"""TV alert coverage — the single registry of every alert Keryx expects to receive.

`alert_observations` answers "what arrived." This answers "what should have," for
**every** alert on every chart — level feeds, overlays, and trade-signal indicators
alike. One row per alert (not per indicator): a single `.pine` chart can emit several
distinct alerts, and each is health-checked in its own right.

**This table is hand-maintained on purpose.** It cannot be derived from the .pine
files: `3HL`/`3LH` are constructed dynamically (the source token IS the pattern, so no
string literal exists), and `RSICTX`/`MACTX`/`SPXCTX`/`ADCTX` are Pine-Log CSV prefixes
that never reach a webhook — a grep-derived registry would mint permanently-dead
phantoms. `tickers` encodes operator intent to receive, not chart presence: Keryx sees
webhooks, never charts, so an indicator sitting on a chart with its alert deleted is
indistinguishable from a dead one (how MES `2DVW` went dark for 41 days).

**One liveness signal per alert, three ways to attest it.** The whole registry reduces
to picking, per alert, *what arrival proves it is alive*:

- **scheduled** — the alert itself arrives on a clock (RVW every 5m). Its own freshness
  is the signal; stale past `max_age_min`.
- **inherited** — event-driven, so its own silence is normal, but its chart also emits a
  scheduled sibling (`inherits`). That sibling's freshness attests the whole chart.
- **heartbeat** — event-driven and the chart emits *nothing* scheduled, so the indicator
  emits a once-a-day "still loaded" ping (~06:35 PT). The ping's freshness is the signal.

An `inherited` alert and a `heartbeat` alert are the same idea — an event alert riding a
reliable-cadence companion — differing only in whether that companion is a real
scheduled feed or a dedicated ping.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

TICKER_UNIVERSE: Final[frozenset[str]] = frozenset({"MNQ", "MES", "SPX"})

# Both futures tickers carry the identical registry — MES mirrors MNQ. A not-yet-wired
# MES chart simply reads STALE until deployed; that is the intended nudge, not a bug.
_MNQ_MES: Final[frozenset[str]] = frozenset({"MNQ", "MES"})
_SPX: Final[frozenset[str]] = frozenset({"SPX"})

Attestation = Literal["scheduled", "inherited", "heartbeat"]


@dataclass(frozen=True)
class SourceSpec:
    """One expected alert. `attestation` picks which of the trailing fields apply.

    scheduled  -> `max_age_min` set;      `inherits` None.
    inherited  -> `max_age_min` None;     `inherits` = the scheduled sibling's `alert`.
    heartbeat  -> `max_age_min` None;     `inherits` None; liveness = the indicator's
                  daily ping OR any event it emits, matched via
                  `_HEARTBEAT_WIRE_TOKEN[indicator]` / `event_tokens`.

    `event_tokens` overrides the wire source token(s) this alert arrives under, for
    heartbeat event-pooling — only needed when the display `alert` isn't the literal
    payload token (3HL/3LH is one row but two tokens). Empty defaults to `(alert,)`.
    """

    alert: str
    description: str
    indicator: str
    chart_tf: str
    tickers: frozenset[str]
    attestation: Attestation
    max_age_min: int | None = None
    inherits: str | None = None
    event_tokens: tuple[str, ...] = ()


# Age is wall-clock, not open-market time, so thresholds must clear the slowest real
# cadence with headroom. Measured on prod (p95 inter-arrival, live rows, both tickers):
# RVW/VPL/2DVW/RSIDIR/TRCDIR ~5m; MA re-emits every 4h (timeframe.change('240')). The
# per-bar sources are the fast tripwire; MA is coarse by construction — it catches a dead
# feed in hours-to-days, not minutes.
REGISTRY: Final[tuple[SourceSpec, ...]] = (
    # --- scheduled level & overlay feeds -----------------------------------------
    # Retired 2026-07-21 with the price feed: RVW, VPL, 2DVW, RSIDIR and TRCDIR fed
    # only price-dependent consumers (CONF, level crosses, KL-TP, qualification), so
    # their emissions were gated off. Their specs are removed rather than left in
    # place because a registered-but-never-arriving source is reported STALE forever
    # and the health sidecar pushes about it on every restart. Nothing inherited from
    # them (TRC is heartbeat-attested, not anchored to TRCDIR) EXCEPT VWBR, which
    # rode RVW's 5m cadence and is now attested by the new PB_ROLLING_VWAP heartbeat.
    # moving-averages runs on an SPX chart too (for E21TAG), and ma_emit is not
    # futures-gated — so MA|SPX arrives every 4h and anchors E21TAG's inheritance.
    SourceSpec(
        "MA", "Moving Averages (5 daily)", "moving-averages", "5", TICKER_UNIVERSE, "scheduled", 300
    ),
    # --- event-driven, riding a scheduled sibling on the same chart --------------
    SourceSpec(
        "EMAX5", "5m 8/21 EMA cross", "moving-averages", "5", _MNQ_MES, "inherited", inherits="MA"
    ),
    SourceSpec("E21TAG", "5m 21-EMA tag", "moving-averages", "5", _SPX, "inherited", inherits="MA"),
    # --- event-driven, attested by the indicator's daily heartbeat ---------------
    # IBFX / PRTHFB / KLX rode KDL's daily cadence until the KDL level webhooks were disabled
    # 2026-08-12; they now ride key-daily-levels' PB_KEY_DAILY_LEVELS heartbeat (KDL spec dropped —
    # a registered-but-never-arriving source reads STALE forever, same reason RVW/VPL were removed).
    SourceSpec("IBFX", "IB forecast", "key-daily-levels", "5", _MNQ_MES, "heartbeat"),
    SourceSpec(
        "PRTHFB", "Prior-RTH failed breakout", "key-daily-levels", "5", _MNQ_MES, "heartbeat"
    ),
    SourceSpec("KLX", "Key-level cross", "key-daily-levels", "5", _MNQ_MES, "heartbeat"),
    SourceSpec("VWBR", "VWAP band reversal", "rolling-vwap", "5", _MNQ_MES, "heartbeat"),
    SourceSpec("FVGNEW", "New FVG zone", "fvg", "5", _MNQ_MES, "heartbeat"),
    SourceSpec("FVGREV", "FVG reversal", "fvg", "5", _MNQ_MES, "heartbeat"),
    SourceSpec("FVGCBO", "FVG compression breakout", "fvg", "5", _MNQ_MES, "heartbeat"),
    SourceSpec(
        "LRCTAG",
        "LRC sigma-band tag/reversal",
        "linear-regression-channel",
        "5",
        _MNQ_MES,
        "heartbeat",
    ),
    SourceSpec("HTFPVTSWP", "HTF pivot sweep", "pivot-reversal", "5", _MNQ_MES, "heartbeat"),
    SourceSpec(
        "3HL/3LH",
        "Successive pivots",
        "pivot-tracker",
        "5",
        _MNQ_MES,
        "heartbeat",
        event_tokens=("3HL", "3LH"),
    ),
    SourceSpec("HREV", "h-pattern reversal", "pivot-tracker", "5", _MNQ_MES, "heartbeat"),
    SourceSpec("NWC", "Noteworthy candle", "noteworthy-candles", "5", _MNQ_MES, "heartbeat"),
    SourceSpec(
        "WYCKSWP", "Wyckoff spring/upthrust", "wyckoff-spring-upthrust", "5", _MNQ_MES, "heartbeat"
    ),
    SourceSpec("QM", "Quasimodo", "quasimodo", "15", _MNQ_MES, "heartbeat"),
    SourceSpec("TRC", "Trend-regime flip", "trend-regime-change", "5", _MNQ_MES, "heartbeat"),
    SourceSpec("SPXSIG", "0DTE reversal (cross/div)", "spx-0dte-reversals", "5", _SPX, "heartbeat"),
    SourceSpec("ADZX", "Weighted A/D zero-cross", "weighted-ad", "5", _SPX, "heartbeat"),
)

# Indicator .pine filename -> the HEARTBEAT payload's `indicator` token on the wire.
# This is the ONE place the legacy PB_* naming survives — a wire-decode detail, not part
# of the schema. Retire it if emit_heartbeat() is ever changed to carry the filename.
_HEARTBEAT_WIRE_TOKEN: Final[dict[str, str]] = {
    "fvg": "PB_FVG",
    "key-daily-levels": "PB_KEY_DAILY_LEVELS",
    "linear-regression-channel": "PB_LRC",
    "pivot-reversal": "PB_PIVOT_REVERSAL",
    "pivot-tracker": "PB_PIVOT_TRACKER",
    "noteworthy-candles": "PB_NOTEWORTHY_CANDLES",
    "wyckoff-spring-upthrust": "PB_WYCKOFF_SPRING_UPTHRUST",
    "quasimodo": "PB_QUASIMODO",
    "rolling-vwap": "PB_ROLLING_VWAP",
    "trend-regime-change": "PB_TREND_REGIME_CHANGE",
    "spx-0dte-reversals": "PB_SPX_0DTE_REV",
    "weighted-ad": "PB_WEIGHTED_AD",
}


def heartbeat_wire_token(indicator: str) -> str | None:
    return _HEARTBEAT_WIRE_TOKEN.get(indicator)


# The system_settings key holding the per-(alert, ticker) notify overrides, stored as a flat
# map keyed by `notify_key(alert, ticker)` -> bool. Absent key = notify ON (the default) —
# only explicit mutes are stored. Consumed by the coverage service (stamps each record's
# `notify`) and the health sidecar (skips muted (alert, ticker) pairs when deciding what to
# page). Per (alert, ticker): the sidecar's `fired` set is keyed the same way, so muting one
# ticker of an alert leaves the others still paging.
NOTIFY_SETTINGS_KEY: Final[str] = "alert_coverage_notify"


def notify_key(alert: str, ticker: str) -> str:
    """The composite key one (alert, ticker) mute is stored under. One spelling, shared by
    the writer (router PUT) and the reader (coverage service) so they can't drift."""
    return f"{alert}|{ticker}"


# Every (alert, ticker) the registry actually covers — the whitelist a notify-override PUT is
# validated against, so a typo or an off-instrument pair (KDL|SPX) can't persist a dead key.
REGISTRY_ALERT_TICKERS: Final[frozenset[tuple[str, str]]] = frozenset(
    (spec.alert, ticker) for spec in REGISTRY for ticker in spec.tickers
)


def heartbeat_event_tokens() -> dict[str, frozenset[str]]:
    """Wire source tokens each heartbeat indicator emits, pooled per indicator.

    A heartbeat-attested alert is alive if its daily ping OR any of these event tokens
    arrived: an indicator firing real alerts today is plainly not dead, even when its
    ping is missing (the 2026-07-10 pivot-tracker/noteworthy/wyckoff case, where the
    heartbeat alerts stopped but the indicators kept firing HREV/NWC/WYCKSWP). Pooling
    per indicator, not per alert, so any one alert on the chart attests the whole chart.
    """
    pool: dict[str, set[str]] = {}
    for spec in REGISTRY:
        if spec.attestation == "heartbeat":
            pool.setdefault(spec.indicator, set()).update(spec.event_tokens or (spec.alert,))
    return {indicator: frozenset(tokens) for indicator, tokens in pool.items()}


# Staleness is only judged once the feed has been expected this long without a break.
# Must exceed the slowest per-bar cadence so a healthy feed has emitted at least once
# since the reopen, and be short enough that a genuinely dead feed is still caught in
# session. See services/coverage._feed_state for the reopen-grace rationale.
REOPEN_GRACE_MIN: Final[int] = 25

# A heartbeat is tied to the 06:30 PT RTH-open bar but its webhook lands a few minutes
# either side of the chart-TF confirm (PB_FVG arrives ~06:33, before the 5m 06:35). This
# grace both (a) delays *requiring* today's beat until fire+grace, and (b) counts a beat
# arriving up to `grace` before the fire time — without it an on-time early beat false-STALEs.
HEARTBEAT_GRACE_MIN: Final[int] = 20

# A heartbeat fires on the confirmed bar that opens at 06:30 PT; wall-clock arrival is
# a pure function of chart TF (1m -> 06:31, 5m -> 06:35, 15m -> 06:45, 1H -> 07:00). The
# anchor MUST be the real arrival, or a false-stale window opens between it and grace.
_HEARTBEAT_FIRE_PT_BY_TF: Final[dict[str, str]] = {
    "1": "06:31",
    "3": "06:33",
    "5": "06:35",
    "15": "06:45",
    "30": "07:00",
    "60": "07:00",
}


def heartbeat_fire_pt(chart_tf: str) -> str:
    return _HEARTBEAT_FIRE_PT_BY_TF.get(chart_tf, "06:35")
