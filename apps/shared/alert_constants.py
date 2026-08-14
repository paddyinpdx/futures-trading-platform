"""
Alert Constants - Shared alert type definitions.

Used by both the webhook (for routing) and the API (for parsing).

Alert Categories:
    - TRADE: Sources stored in trade_alerts. May trigger trades when enabled
      on a profile (FVGREV, BBREV_CROSS) OR TTS-only / push-only and unable to
      open trades (NWC, SPX_0DTE_REV_CROSS, SPX_0DTE_REV_DIV, VMVTREG, LRCTAG,
      ADZX — see TTS_ONLY_SOURCES in
      services/data_availability.py). NWC ("noteworthy candle") is the single
      generic heads-up source from noteworthy-candles.pine; its formation type rides in
      the payload (SUBTYPE/LABEL), not in the source code.
    - CONTEXT: Market data used for trade qualification (KDL, VPL, MA, FVGNEW, FVGFILL, SUP, RES, etc.)
      A non-pipe (sourceless) message is treated as 'trade' so it reaches the manual-alert
      TTS path. An unrecognized pipe source routes here (the level stream), where the
      context handler logs and drops it — nothing is stored. (The old 'proximity' →
      level_alerts store was removed.)
"""

# Trade alert source prefixes — stored in trade_alerts. Trade-opening vs
# TTS-only split is enforced in services/data_availability.py.
TRADE_ALERT_SOURCES = {
    "NWC",
    "FVGREV",
    "FVGCBO",
    "BBREV_CROSS",
    "SPX_0DTE_REV_CROSS",
    "SPX_0DTE_REV_DIV",
    "VMVTREG",
    "LRCTAG",
    "HTFPVTSWP",
    "ADZX",
    "EMATAG",
    "TRC",
}

# Context alert source prefixes - these provide market context data
# Used by TradeAlertQualifier to adjust confidence scores
# Stored in levels, zones, conditions, gaps tables
CONTEXT_ALERT_SOURCES = {
    "KDL",  # Key Daily Levels
    "VPL",  # Volume Profile Levels (POC, VAH, VAL)
    "FVGNEW",  # FVG new zone confirmed (fires mid-bar)
    "FVGFILL",  # FVG fill notification
    "SUP",  # S/R consolidation zone (support - breakout up)
    "RES",  # S/R consolidation zone (resistance - breakout down)
    "SUPFILL",  # S/R zone filled (support invalidated)
    "RESFILL",  # S/R zone filled (resistance invalidated)
    "MA",  # Moving Averages
    "RVW",  # Rolling VWAP
    "2DVW",  # 2-Day VWAP
    "PRICE",  # Price updates
}

# Companion notification sources — stored in trade_alerts for Alerts-page
# visibility and announced via TTS + push, but DELIBERATELY NOT in
# TRADE_ALERT_SOURCES so they never publish TradeAlertStoredEvent and never
# reach the qualifier / trade-opening path. Routed to the trade stream (so the
# API trade consumer picks them up) and handled by a dedicated TTS-only branch
# in handle_trade_alert that stores with publish_event=False.
#   WYCKSWP — wyckoff-spring-upthrust.pine spring/upthrust reversals (manual
#             companion; TF rides in the payload JSON, driving push priority)
#   QM      — quasimodo.pine over-and-under reversals (manual companion; same
#             TF-in-payload → push-priority scheme)
#   3HL/3LH — pivot-tracker.pine successive-pivot heads-up (manual companion;
#             the source token IS the pattern; TF rides in the payload, ≥15m
#             stamps a P1 push token; both share one Keryx notification toggle)
#   HREV    — pivot-tracker.pine "h"-pattern reversal (manual companion; the source
#             token IS the pattern; the LABEL distinguishes possible vs confirmed;
#             the indicator stamps a P1 push token on every fire)
TTS_ONLY_DISPLAY_SOURCES = {
    "WYCKSWP",
    "QM",
    "3HL",
    "3LH",
    "HREV",
}

# Indicator-detected "Level Crosses" notification sources (moving-averages.pine).
# Advisory: NOT in TRADE_ALERT_SOURCES and NEVER stored (no trade_alerts row) — routed
# to the trade stream so the API trade consumer picks them up, then handled by the
# dedicated _handle_indicator_level_cross branch in handle_trade_alert (ephemeral
# TTS/push gated on their level_cross.* events). Mirror of the same set in
# apps/api/constants/alert_sources.py.
#   EMAX5  — 5m 8/21 EMA golden/death cross (any symbol)
#   E21TAG — 5m 21-EMA touch-and-go tag (SPX only; the indicator gates the webhook)
INDICATOR_LEVEL_CROSS_SOURCES = {
    "EMAX5",
    "E21TAG",
}

# IB-Related Forecast alert sources (key-daily-levels.pine IB cockpit). Advisory: NOT
# in TRADE_ALERT_SOURCES and NEVER stored — routed to the trade stream so the API trade
# consumer picks them up, then handled by _handle_ib_forecast in handle_trade_alert
# (ephemeral TTS/push gated on trade_alerts.ibfx). Mirror in apps/api/constants.
#   IBFX — IB trend/fade/target/no-commit forecast
IB_FORECAST_SOURCES = {
    "IBFX",
}

# VWAP ±1σ band reversal cockpit (rolling-vwap.pine VWBR). Same ephemeral-advisory
# contract as IBFX: NOT in TRADE_ALERT_SOURCES, NEVER stored, routed to the trade stream
# so the API trade consumer picks it up, then handled by the forecast-advisory handler
# (TTS/push gated on trade_alerts.vwbr). Mirror in apps/api/constants.
#   VWBR — daily-VWAP ±1σ cross → confirmed-reclaim → fade / continuation (MES/MNQ; 5m chart)
VWAP_REVERSAL_SOURCES = {
    "VWBR",
}

# Prior-RTH failed breakout (key-daily-levels.pine PRTHFB). Same ephemeral-advisory
# contract as IBFX/VWBR. Was a Keryx-native PriceUpdatedEvent detector until the price
# feed was retired 2026-07-21; ported to Pine, where the 5m bars and the prior-RTH
# extremes are both chart-native. Mirror in apps/api/constants.
#   PRTHFB — prior RTH high/low take-out → hold → reclaim (MES/MNQ; 5m chart)
PRIOR_RTH_FB_SOURCES = {
    "PRTHFB",
}

# Key-level cross alerts (key-daily-levels.pine KLX). Same ephemeral-advisory contract as
# IBFX/VWBR/PRTHFB: NOT in TRADE_ALERT_SOURCES, NEVER stored, routed to the trade stream so
# the API trade consumer picks it up, then handled by the forecast-advisory handler (TTS/push
# gated on trade_alerts.klx). Mirror in apps/api/constants.
#   KLX — prior RTH high/low or developing-week high/low cross (MES/MNQ; 5m/15m chart)
KEY_LEVEL_CROSS_SOURCES = {
    "KLX",
}

# Range-bias flip alerts (range-bias.pine RBFLIP). Same ephemeral contract as IBFX/VWBR/KLX:
# NOT in TRADE_ALERT_SOURCES, NEVER stored, routed to the trade stream so the API trade consumer
# picks it up, then handled by _handle_range_bias_flip in handle_trade_alert. The indicator fires
# ONE alert per sticky-range bias flip on a fixed TF set (1/3/5/15/60/120/240m); Keryx gates TTS +
# push PER TF on that TF's trade_alerts.range_bias_flip_<tf>m event. Mirror in apps/api/constants.
#   RBFLIP — sticky-range bias flip (payload RBFLIP|TICKER|DIR|TF|PRICE)
RANGE_BIAS_FLIP_SOURCES = {
    "RBFLIP",
}

# Range-bias aligned entry-flip alerts (range-bias.pine RBALIGN). Same ephemeral contract as
# RBFLIP: NOT in TRADE_ALERT_SOURCES, NEVER stored, routed to the trade stream so the API trade
# consumer picks it up, then handled by _handle_range_bias_align in handle_trade_alert. The
# indicator fires ONE alert when the entry TF flips into an HTF range's direction; the HTF range
# (240/120/60/30m) is its own operator toggle (trade_alerts.range_bias_align_<htf>m), so Keryx
# gates TTS + push PER HTF range. Mirror in apps/api/constants.
#   RBALIGN — aligned entry-TF flip (payload RBALIGN|TICKER|DIR|HTF|ENTRYTF|DEPTH)
RANGE_BIAS_ALIGN_SOURCES = {
    "RBALIGN",
}

# Value-area tag alerts (volume-profile-hd.pine PDVATAG/ONVATAG). Same ephemeral contract as
# RBFLIP/KLX: NOT in TRADE_ALERT_SOURCES, NEVER stored, routed to the trade stream so the API
# trade consumer picks it up, then handled by _handle_value_area_tag. One alert per session
# (arm-then-tag) when price first tags a prior value-area edge; one operator toggle per source
# (trade_alerts.pdvatag / trade_alerts.onvatag), the tagged side (vah/val) rides in the payload
# for the spoken phrase. Mirror in apps/api/constants.
#   PDVATAG — prior-RTH value-area high/low tag (payload PDVATAG|TICKER|SIDE|PRICE)
#   ONVATAG — prior-ON value-area high/low tag, RTH only (payload ONVATAG|TICKER|SIDE|PRICE)
VALUE_AREA_TAG_SOURCES = {
    "PDVATAG",
    "ONVATAG",
}

# Directional-overlay sources for the native confluence engine. NOT trade alerts
# and NOT levels — each carries a current bull/bear/none read the engine folds into
# a confluence grade. They carry a pipe source, so get_alert_type routes them to the
# context (level) stream like any other non-trade source; the context handler stores
# them in directional_states (not the levels table).
#   RSIDIR — adaptive-rsi.pine current RSI directional bias
#   TRCDIR — trend-regime-change.pine current regime bias
DIRECTIONAL_STATE_SOURCES = {
    "RSIDIR",
    "TRCDIR",
}

# Backwards compatibility alias (will be removed in future)
LEVEL_ALERT_SOURCES = CONTEXT_ALERT_SOURCES


def get_alert_type(message: str) -> str:
    """
    Determine the alert category from message content.

    Args:
        message: Raw alert message from TradingView

    Returns:
        "trade" for trade alerts (FVGREV, BBREV_CROSS, NWC, etc.) and sourceless
            plain-text (which the trade handler announces via the manual-alert TTS path)
        "context" for context alerts (KDL, VPL, MA, SUP, RES, etc.) AND for unrecognized
            pipe sources — both go to the level stream, where the context handler stores
            known types and logs-and-drops the rest (nothing is silently stored)
    """
    if "|" not in message:
        # Non-pipe-delimited messages are treated as trade alerts
        # (natural language trade signals → manual-alert TTS path)
        return "trade"

    parts = message.split("|")
    if len(parts) < 2:
        return "context"

    source = parts[0].strip().upper()

    # HEARTBEAT is a liveness ping handled inside handle_trade_alert
    # (short-circuits before any trade logic). Routed via the trade stream
    # so the API's trade consumer picks it up.
    if (
        source == "HEARTBEAT"
        or source in TRADE_ALERT_SOURCES
        or source in TTS_ONLY_DISPLAY_SOURCES
        or source in INDICATOR_LEVEL_CROSS_SOURCES
        or source in IB_FORECAST_SOURCES
        or source in VWAP_REVERSAL_SOURCES
        or source in PRIOR_RTH_FB_SOURCES
        or source in KEY_LEVEL_CROSS_SOURCES
        or source in RANGE_BIAS_FLIP_SOURCES
        or source in RANGE_BIAS_ALIGN_SOURCES
        or source in VALUE_AREA_TAG_SOURCES
    ):
        return "trade"
    else:
        # CONTEXT sources are stored by the context handler; an unrecognized source
        # also routes here (same level stream) and is logged-and-dropped there.
        return "context"
