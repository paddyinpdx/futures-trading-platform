"""
Pydantic model for the Notifications feature — the single source of truth for all
user-facing TTS + push settings.

Stored as one JSONB blob under the ``notifications_config`` key in system_settings
(the ``confluence_config`` pattern). This replaces the old scattered ``tts_*`` keys
and adds per-event push control, user-defined custom rules, and the level-cross set.

Scope rule (owner's): hardcoded system/safety notifications (IBKR/bracket CRITICAL,
reconciliation, health, server errors, rollover, exit-fill warnings, trade-error and
profile-change TTS) are NOT modelled here — they stay hardcoded in their call sites.
This config governs *trading* notifications only. See plans/notifications-ui.md.

Waking Hours are NOT persisted here — they live in the existing ``push_quiet_*``
system_settings keys (the runtime pushover config reads them). The settings endpoint
derives ``WakingHours`` from that quiet window on read and writes it back on save, so
the API DTO stays whole while each field keeps a single storage home.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

# UI label -> Pushover semantics:
#   waking     = P1, downgrades to P0 inside the quiet window (waking hours only)
#   all_hours  = P1 with bypass_quiet_downgrade (buzzes at any hour)
#   critical   = P2 emergency (repeats until acked, breaks through DND)
_HHMM = r"^([01]\d|2[0-3]):[0-5]\d$"

PushPriorityT = Literal["waking", "all_hours", "critical"]
VoiceRole = Literal["scheduled", "bullish", "bearish", "default"]
ConditionType = Literal["time_of_day"]


class EventNotify(BaseModel):
    """How a single built-in event notifies. ``push_priority`` is ignored when
    ``push`` is False."""

    model_config = ConfigDict(extra="forbid")

    tts: bool = True
    push: bool = False
    push_priority: PushPriorityT = "waking"


class TimeCondition(BaseModel):
    """Time-of-day trigger for a custom rule. The only condition type in v1; the
    ``type`` discriminator is here so the model can grow price/PnL/session triggers."""

    model_config = ConfigDict(extra="forbid")

    type: ConditionType = "time_of_day"
    time: str = Field(..., description="Trigger time, 'HH:MM' Pacific.")
    days: list[str] = Field(
        default_factory=lambda: ["mon", "tue", "wed", "thu", "fri"],
        description="Weekdays the rule fires on (mon..sun).",
    )
    skip_holidays: bool = True
    early_close_only: bool = False
    skip_early_close: bool = False


# Dropped when scheduled/random messages became TTS-only. Kept as a strip set so
# extra="forbid" doesn't 422 on blobs still carrying these leaves (see the mode=before
# validator on CustomRule).
_REMOVED_MESSAGE_KEYS = {"tts", "push", "push_priority"}


class CustomRule(BaseModel):
    """A user-defined message spoken when its time-of-day condition fires. TTS-only."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., description="Stable client-generated id (uuid).")
    name: str = Field(..., description="Friendly label for the rule.")
    message: str = Field(..., description="The text spoken.")
    voice: VoiceRole = "scheduled"
    condition: TimeCondition
    enabled: bool = True

    @model_validator(mode="before")
    @classmethod
    def _strip_removed(cls, data: object) -> object:
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if k not in _REMOVED_MESSAGE_KEYS}
        return data


class RandomMessage(BaseModel):
    """A user-defined message spoken ``qty_per_session`` times at random moments across
    the trading session. TTS-only; no time-of-day condition."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., description="Stable client-generated id (uuid).")
    name: str = Field(..., description="Friendly label.")
    message: str = Field(..., description="The text spoken.")
    voice: VoiceRole = "scheduled"
    qty_per_session: int = Field(
        default=1,
        ge=1,
        le=100,
        description="How many times this message is spoken at random during the session.",
    )
    enabled: bool = True


class WakingHours(BaseModel):
    """The awake window (PT). Its complement is the push quiet window. Stored in the
    ``push_quiet_*`` keys, not the blob — see module docstring."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    start: str = Field("05:30", description="Waking start (HH:MM PT) — the quiet window END.")
    end: str = Field("22:00", description="Waking end (HH:MM PT) — the quiet window START.")


def _default_voices() -> dict[VoiceRole, str]:
    return {"scheduled": "Ruth", "bullish": "Ruth", "bearish": "Matthew", "default": "Ruth"}


# Per-ticker mute set for the range-bias notifications (RBFLIP / RBALIGN). Each is a plain
# on/off that gates the whole ticker (both TTS and push) — ANDed with the per-TF/HTF event
# toggle: a range-bias notification fires only when BOTH its ticker AND its TF are on. These
# are futures ROOTS; range-bias.pine sends contract tickers (MGC1!, MESH26, …), so the gate
# maps the incoming ticker to its root before the lookup.
RANGE_BIAS_TICKERS: tuple[str, ...] = ("MNQ", "MES", "MGC", "MCL")


def range_bias_ticker_root(ticker: str) -> str:
    """Map a contract ticker to its range-bias mute-toggle root (e.g. MGC1! → MGC,
    MESH26 → MES). Returns the input unchanged when it matches no known root, so an
    off-list ticker fails open (not muted)."""
    t = ticker.upper()
    for root in RANGE_BIAS_TICKERS:
        if t.startswith(root):
            return root
    return t


def _default_range_bias_tickers() -> dict[str, bool]:
    return {t: True for t in RANGE_BIAS_TICKERS}


class NotificationsConfig(BaseModel):
    """Full notifications configuration (the API DTO)."""

    model_config = ConfigDict(extra="forbid")

    waking_hours: WakingHours = Field(default_factory=WakingHours)
    voices: dict[VoiceRole, str] = Field(default_factory=_default_voices)
    events: dict[str, EventNotify] = Field(default_factory=dict)
    # Range-bias per-ticker mutes (RBFLIP / RBALIGN). Each maps a futures root
    # (RANGE_BIAS_TICKERS) → enabled; a muted ticker suppresses that section's
    # notifications entirely, regardless of the per-TF/HTF event toggles (AND gate).
    range_bias_flip_tickers: dict[str, bool] = Field(default_factory=_default_range_bias_tickers)
    range_bias_align_tickers: dict[str, bool] = Field(default_factory=_default_range_bias_tickers)
    custom_rules: list[CustomRule] = Field(default_factory=list)
    random_messages: list[RandomMessage] = Field(default_factory=list)
    level_cross_within_pts: float = Field(
        default=30.0,
        gt=0,
        description="Fire a level-cross notification when price comes within this many "
        "MNQ points of a watched level (auto-scaled for MES). Re-arms when price backs off.",
    )
    level_cross_cooldown_min: float = Field(
        default=5.0,
        ge=0,
        description="Minimum minutes between level-cross notifications for the SAME level "
        "(tracked per level). Suppresses repeats when price oscillates across the band. "
        "0 = no time cooldown (only the proximity re-arm gates repeats).",
    )
    level_cross_cooldown_move_pts: float = Field(
        default=50.0,
        ge=0,
        description="Bypass the level-cross cooldown when price has moved at least this many "
        "MNQ points from where the level last fired (auto-scaled for MES) — so a genuinely "
        "new swing still announces. 0 = time cooldown only (no move-based bypass).",
    )
    # Special-case levels (SPECIAL_LEVEL_CROSS_NAMES) opt out of the four knobs above
    # and use these instead: a tighter touch band, a wall-clock window, and a long
    # cooldown with no move-based bypass.
    level_cross_special_within_mnq_pts: float = Field(
        default=5.0,
        gt=0,
        description="Touch band for the special-case levels on NQ-family tickers. Not "
        "auto-scaled — MES has its own field, since the 0.4x point scale would give 2.0.",
    )
    level_cross_special_within_mes_pts: float = Field(
        default=1.0,
        gt=0,
        description="Touch band for the special-case levels on ES-family tickers.",
    )
    # Validated here, not in the subscriber: a malformed HH:MM would raise inside the
    # detector's broad except, silently killing every level-cross announcement.
    level_cross_special_start: str = Field(
        default="15:00",
        pattern=_HHMM,
        description="Special-case levels announce only at or after this PT wall-clock time.",
    )
    level_cross_special_end: str = Field(
        default="22:00",
        pattern=_HHMM,
        description="Special-case levels go silent at this PT wall-clock time. Defaults abut "
        "the quiet-window start, so a 'waking' P1 push is never downgraded inside the window.",
    )
    level_cross_special_cooldown_min: float = Field(
        default=60.0,
        ge=0,
        description="Minutes between announcements for the SAME special-case level (per "
        "ticker). 60 = one hour (12 bars on a 5m chart). The level_cross_cooldown_move_pts "
        "bypass does NOT apply to these levels.",
    )
    level_cross_include_price_in_tts: bool = Field(
        default=False,
        description="Include the crossing price in the spoken level-cross TTS. Off = the "
        "level name + approach side only. Push text is unaffected.",
    )
    level_cross_confluence_pts: float = Field(
        default=15.0,
        gt=0,
        description="When two or more watched levels sit within this many MNQ points of each "
        "other (auto-scaled for MES), announce them together with confluence phrasing instead "
        "of one announcement per level. Each clustered level's cooldown/re-arm state still "
        "updates as if it had fired on its own.",
    )
    level_cross_min_confluence: int = Field(
        default=3,
        ge=1,
        description="Minimum number of watched levels within level_cross_confluence_pts of each "
        "other before a level cross is announced. 3 (default) = only announce a real confluence; "
        "1 = single-level crosses also announce (no confluence required). Levels below the "
        "threshold still update their cooldown/re-arm state.",
    )
    # TTS pronunciation overrides, merged OVER constants/phonetics.py defaults. phonetics:
    # acronym (UPPER) -> spoken; word_phonetics: whole word (lower) -> spoken.
    phonetics: dict[str, str] = Field(default_factory=dict)
    word_phonetics: dict[str, str] = Field(default_factory=dict)
    candle_narrative_min_tf: Literal["5m", "15m", "1h", "4h"] = Field(
        default="5m",
        description="Finest candle-close narrative announced: that timeframe and every "
        "coarser one fire; finer boundaries are silenced (e.g. 15m → 15m/1h/4h, not 5m).",
    )

    @model_validator(mode="after")
    def _canonicalize_range_bias_tickers(self) -> "NotificationsConfig":
        """Keep both range-bias ticker maps to the canonical RANGE_BIAS_TICKERS set: backfill
        any missing root as enabled (so an older blob predating a root still fires) and drop
        off-list keys, so the API always returns exactly the four toggles the UI renders."""
        for attr in ("range_bias_flip_tickers", "range_bias_align_tickers"):
            src = getattr(self, attr)
            setattr(self, attr, {t: bool(src.get(t, True)) for t in RANGE_BIAS_TICKERS})
        return self


# ---------------------------------------------------------------------------
# Event registry — the built-in events the tab manages. Defaults preserve today's
# behavior: TTS on where the old tts_* default was True, push on where the event
# pushes today (mapped to the nearest priority). Unknown event ids fail open to
# (tts=True, push=False) in NotificationPreferences, so a new trade-alert source
# still speaks by default with no config churn — matching the NWC design.
# ---------------------------------------------------------------------------

_ON = EventNotify(tts=True, push=True, push_priority="waking")
_TTS_ONLY = EventNotify(tts=True, push=False)
_TTS_OFF = EventNotify(tts=False, push=False)

# Level-cross feeds beyond KDL/VPL: daily MAs (MA source), rolling VWAPs + their
# ±1σ bands (RVW), and the 2-day VWAP (2DVW). Built once so EVENT_DEFAULTS and
# LEVEL_CROSS_MAP stay in sync; all default off (operator opts in).
_MA_LEVELS = ("D5SMA", "D8EMA", "D21EMA", "D50SMA", "D200SMA")
_VWAP_PERIODS = ("d", "w", "m", "q", "y")


def _build_extra_level_cross() -> dict[str, tuple[str, str]]:
    out: dict[str, tuple[str, str]] = {}
    for name in _MA_LEVELS:
        out[f"level_cross.{name.lower()}"] = ("MA", name)
    for p in _VWAP_PERIODS:
        out[f"level_cross.vwap_{p}"] = ("RVW", f"rvw_{p}")
        out[f"level_cross.vwap_{p}_u1"] = ("RVW", f"rvw_{p}_u1")
        out[f"level_cross.vwap_{p}_l1"] = ("RVW", f"rvw_{p}_l1")
    out["level_cross.vwap_2d"] = ("2DVW", "2dvw")
    return out


_EXTRA_LEVEL_CROSS: dict[str, tuple[str, str]] = _build_extra_level_cross()

# VPL feeds beyond the composite POC/VAH/VAL (mapped in LEVEL_CROSS_MAP below): the
# composite's primary HVN/LVN nodes, the current-session profile, and the prior
# completed RTH profile — all fanned into levels rows by _parse_vpl_json.
_VPL_EXTRA_LEVEL_CROSS: dict[str, tuple[str, str]] = {
    "level_cross.composite_hvn1": ("VPL", "c_hvn1"),
    "level_cross.composite_lvn1": ("VPL", "c_lvn1"),
    "level_cross.session_poc": ("VPL", "s_poc"),
    "level_cross.session_vah": ("VPL", "s_vah"),
    "level_cross.session_val": ("VPL", "s_val"),
    "level_cross.prior_poc": ("VPL", "p_poc"),
    "level_cross.prior_vah": ("VPL", "p_vah"),
    "level_cross.prior_val": ("VPL", "p_val"),
}

# Range-bias flip TFs (range-bias.pine RBFLIP) — the fixed set the indicator alerts on. Each TF is an
# independent operator toggle in Notifications → "Range Bias Flips"; "on" = TTS + push (the _ON
# default). RBFLIP is ephemeral (never stored). _handle_range_bias_flip resolves the payload's TF to
# its event id here (the source is one token, RBFLIP, so this can't go through event_for_source).
RANGE_BIAS_FLIP_TFS: tuple[str, ...] = ("1", "3", "5", "15", "60", "120", "240")
RANGE_BIAS_FLIP_EVENTS: dict[str, str] = {
    tf: f"trade_alerts.range_bias_flip_{tf}m" for tf in RANGE_BIAS_FLIP_TFS
}

# Range-bias aligned-entry HTF ranges (range-bias.pine RBALIGN) — the fixed HTF set whose ranges
# an aligned entry-TF flip is reported against. Each HTF range is an independent operator toggle in
# Notifications → "Range Bias — Aligned Entries"; "on" = TTS + push (the _ON default). RBALIGN is
# ephemeral (never stored). _handle_range_bias_align resolves the payload's HTF to its event id here
# (the source is one token, RBALIGN, so this can't go through event_for_source).
RANGE_BIAS_ALIGN_HTFS: tuple[str, ...] = ("240", "120", "60", "30")
RANGE_BIAS_ALIGN_EVENTS: dict[str, str] = {
    htf: f"trade_alerts.range_bias_align_{htf}m" for htf in RANGE_BIAS_ALIGN_HTFS
}

EVENT_DEFAULTS: dict[str, EventNotify] = {
    # Trade alerts (+ CONF)
    "trade_alerts.fvgrev": _TTS_ONLY,
    "trade_alerts.spx_0dte_rev_cross": _ON,
    "trade_alerts.spx_0dte_rev_div": _ON,
    # NWC + WYCKSWP push on by default, but the indicator only stamps a push token on
    # the higher timeframes (NWC ≥15m, WYCKSWP ≥1H) — so lower TFs stay TTS-only even
    # with the toggle on, and the toggle is the master kill-switch for all their pushes.
    "trade_alerts.nwc": _ON,
    # 3HL + 3LH (successive-pivot runs) share ONE toggle (event_for_source maps both
    # to this id). Mirrors NWC: push on by default, but the indicator only stamps a
    # push token at ≥15m so lower TFs stay TTS-only.
    "trade_alerts.successive_pivots": _ON,
    # HREV ("h"-pattern reversal). Single source → its own toggle. Top-tier setup:
    # the indicator stamps a P1 push token on every fire (possible + confirmed), so
    # this toggle is the master kill-switch for those pushes.
    "trade_alerts.hrev": _ON,
    "trade_alerts.wyckswp": _ON,
    "trade_alerts.qm": _ON,
    "trade_alerts.lrctag": _ON,
    "trade_alerts.htfpvtswp": _ON,
    "trade_alerts.adzx": _ON,
    "trade_alerts.trc": _ON,
    "trade_alerts.vmvtreg": _TTS_OFF,  # retired 2026-06-13 (TRC replaced it)
    "trade_alerts.conf": _TTS_ONLY,  # confluence advisory (push_mode was Off)
    "trade_alerts.ibfx": _TTS_ONLY,  # IB-Related Forecast (ephemeral, never stored)
    "trade_alerts.vwbr": _TTS_ONLY,  # VWAP band reversal (ephemeral, never stored)
    # Prior-RTH failed breakout, ported to key-daily-levels.pine 2026-07-21. Pushes
    # (unlike its TTS-only IBFX/VWBR siblings) because the native detector it replaced
    # did, and it fires only on a reclaim — an actionable moment, not commentary. The
    # indicator's own cooldown rate-limits repeats on the same level.
    "trade_alerts.prthfb": _ON,
    # Key-level cross (prior RTH high/low, developing-week high/low) from key-daily-levels.pine.
    # Pushes by default like PRTHFB — a cross is an actionable moment. The indicator arms only
    # after 17:00 PT on the 2nd trading day and fires once per session per level.
    "trade_alerts.klx": _ON,
    # Range-bias flips (range-bias.pine RBFLIP), one toggle per alerted TF. Default _ON
    # (TTS + push) — "on" means both, matching the operator's frontend on/off. Ephemeral.
    **{eid: _ON for eid in RANGE_BIAS_FLIP_EVENTS.values()},
    # Range-bias aligned entry-flips (range-bias.pine RBALIGN), one toggle per HTF range
    # (240/120/60/30m). Default _ON (TTS + push). Ephemeral (never stored).
    **{eid: _ON for eid in RANGE_BIAS_ALIGN_EVENTS.values()},
    # Value-area tags (volume-profile-hd.pine PDVATAG/ONVATAG), one toggle per source; the
    # tagged side (vah/val) rides in the payload for the phrase. Default _ON (TTS + push).
    "trade_alerts.pdvatag": _ON,  # prior-RTH value-area edge tag (ephemeral, never stored)
    "trade_alerts.onvatag": _ON,  # prior-ON value-area edge tag, RTH only (ephemeral)
    "trade_alerts.manual": _ON,  # P1/P1!/P2 payload tokens override this toggle + priority
    # Native scenario detectors (advisory only, fire at the setup's actionable moment).
    # Same default as the Confluence advisory (TTS-only) — surfaced as "Native Alerts".
    "native_alerts.prior_rth_failed_breakout": _TTS_ONLY,
    # Trade lifecycle
    "lifecycle.opens": _ON,
    "lifecycle.closes": _ON,
    "lifecycle.partials": _ON,
    "lifecycle.approval": _ON,
    "lifecycle.cancels": _TTS_ONLY,
    "lifecycle.dir_bias_block": _ON,
    # Market context
    "market.gaps": _TTS_ONLY,
    "market.fvg_new": _ON,
    "market.candle_narrative": _TTS_OFF,
    # Level crosses (dormant until now — default off, operator opts in)
    "level_cross.prior_rth_high": _TTS_OFF,
    "level_cross.prior_rth_low": _TTS_OFF,
    "level_cross.on_high": _TTS_OFF,
    "level_cross.on_low": _TTS_OFF,
    "level_cross.settlement": _TTS_OFF,
    "level_cross.poc": _TTS_OFF,
    "level_cross.vah": _TTS_OFF,
    "level_cross.val": _TTS_OFF,
    "level_cross.prior_halfback": _TTS_OFF,
    # Moving averages + VWAPs (+2-day) — same default-off posture.
    **{eid: _TTS_OFF for eid in _EXTRA_LEVEL_CROSS},
    # VPL session / prior / HVN-LVN — same default-off posture.
    **{eid: _TTS_OFF for eid in _VPL_EXTRA_LEVEL_CROSS},
    # Indicator-detected level crosses (moving-averages.pine webhooks; ephemeral, not
    # stored). TTS ON by default (preserves the old manual-path cross announcement);
    # push off — operator opts in per event. NOT in LEVEL_CROSS_MAP (webhook-driven,
    # not a native price-vs-level cross).
    "level_cross.ema_cross_5m": _TTS_ONLY,
    "level_cross.spx_ema21_tag": _TTS_ONLY,
}

# Indicator webhook source -> its level_cross.* event id. These fire from
# moving-averages.pine (EMAX5 cross, E21TAG 21-EMA tag), NOT from LevelCrossSubscriber,
# so they live outside LEVEL_CROSS_MAP; _handle_indicator_level_cross resolves the event.
INDICATOR_LEVEL_CROSS_EVENTS: dict[str, str] = {
    "EMAX5": "level_cross.ema_cross_5m",
    "E21TAG": "level_cross.spx_ema21_tag",
}

# level_cross event id -> (levels.source, levels.name) it fires on.
LEVEL_CROSS_MAP: dict[str, tuple[str, str]] = {
    "level_cross.prior_rth_high": ("KDL", "prior_rth_high"),
    "level_cross.prior_rth_low": ("KDL", "prior_rth_low"),
    "level_cross.on_high": ("KDL", "on_high"),
    "level_cross.on_low": ("KDL", "on_low"),
    "level_cross.settlement": ("KDL", "settlement"),
    "level_cross.prior_halfback": ("KDL", "prior_halfback"),
    "level_cross.poc": ("VPL", "c_poc"),
    "level_cross.vah": ("VPL", "c_vah"),
    "level_cross.val": ("VPL", "c_val"),
    **_EXTRA_LEVEL_CROSS,
    **_VPL_EXTRA_LEVEL_CROSS,
}

# levels.name values (the LEVEL_CROSS_MAP value tuple's second element) that the operator
# treats as overnight magnets rather than ordinary levels. They ignore level_cross_within_pts,
# _cooldown_min, _cooldown_move_pts and _min_confluence, using the level_cross_special_* knobs
# instead. Settlement is restamped ~15:05 PT and the prior RTH POC finalizes at the RTH close,
# which is why the window opens at 15:00.
SPECIAL_LEVEL_CROSS_NAMES: frozenset[str] = frozenset({"settlement", "p_poc"})

# Events routed to the louder "trades" Pushover app; everything else → "alerts".
_TRADES_CHANNEL_EVENTS: frozenset[str] = frozenset(
    {
        "lifecycle.opens",
        "lifecycle.closes",
        "lifecycle.partials",
        "lifecycle.dir_bias_block",
    }
)


def channel_for(event_id: str) -> Literal["alerts", "trades"]:
    """Pushover channel for an event. Fixed policy, not operator-configurable."""
    return "trades" if event_id in _TRADES_CHANNEL_EVENTS else "alerts"


def resolve_priority(priority: PushPriorityT) -> tuple[int, bool]:
    """Map a UI priority label to (pushover_priority, bypass_quiet_downgrade)."""
    if priority == "critical":
        return 2, False
    if priority == "all_hours":
        return 1, True
    return 1, False  # waking


def event_for_source(source: str) -> str:
    """Resolve the trade-alert event id for a webhook source (NWC-style: one id per
    source, formation rides in the payload). 3HL/3LH are two sources (the token IS
    the pattern) but share ONE operator toggle."""
    if source.upper() in ("3HL", "3LH"):
        return "trade_alerts.successive_pivots"
    return f"trade_alerts.{source.lower()}"


def default_notifications_config() -> NotificationsConfig:
    return NotificationsConfig(events=dict(EVENT_DEFAULTS))
