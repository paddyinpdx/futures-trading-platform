"""
Alert Handlers

Handles TradingView alerts for levels, zones, prices, and trade alerts.

Event-driven flow for trade alerts:
    1. Handler parses alert → TradeAlertService.store_trade_alert()
    2. TradeAlertService stores alert → publishes TradeAlertStoredEvent
    3. TradeAlertTTSSubscriber → TTS announcement
    4. AlertQualifierSubscriber → qualification → TradeAlertQualifiedEvent
    5. TradeOpeningSubscriber → trade opening decision

Alert routing:
    - TRADE alerts (PWR, FVGREV, BBREV) → TradeAlertService → trade_alerts table
    - CONTEXT alerts (KDL, MPL, MA, etc.) → ContextAlertService → levels/zones tables
    - Plain-text (sourceless) TV alerts → announced (manual-alert TTS path)
    - An unrecognized non-empty source is logged and dropped — never stored. The old
      proximity/level_alerts store was removed (it silently swallowed source-list drift,
      the FVGCBO incident).
"""

import re
from collections.abc import Mapping
from datetime import datetime, timezone

from typing import Literal, cast

from domain.types import (
    ContextAlertResult,
    ParsedDirectionalAlertDict,
    ParsedLevelsAlertDict,
    ParsedSingleLevelAlertDict,
    ParsedZoneNewAlertDict,
)

from constants.alert_sources import (
    FORECAST_ADVISORY_META,
    FORECAST_ADVISORY_SOURCES,
    INDICATOR_LEVEL_CROSS_SOURCES,
    RANGE_BIAS_ALIGN_SOURCES,
    RANGE_BIAS_FLIP_SOURCES,
    TRADE_ALERT_SOURCES,
    TTS_ONLY_DISPLAY_SOURCES,
    VALUE_AREA_TAG_SOURCES,
)
from services.alerts._parser import (
    extract_price_from_message,
    parse_context_alert,
    parse_trade_alert,
)
from schemas.alerts import TradeAlertRequest
from services.alerts import (
    TradeAlertService,
    ContextAlertService,
)
from utils.logger import log_debug, log_error, log_info, log_warning
from services.rollover_service import adjust_alert_price, get_active_adjustment
from utils.ticker import PRIMARY_TICKERS, extract_message_ticker, normalize_ticker
from schemas.notifications import (
    INDICATOR_LEVEL_CROSS_EVENTS,
    RANGE_BIAS_ALIGN_EVENTS,
    RANGE_BIAS_FLIP_EVENTS,
    event_for_source,
)
from services.notification_preferences import (
    push_target,
    range_bias_ticker_enabled,
    send_event_push,
    tts_enabled,
)
from services.tts_service import announce, select_icons
from utils.tts_formatters import (
    format_qm_for_push,
    format_qm_for_tts,
    format_successive_pivots_for_push,
    format_successive_pivots_for_tts,
    format_wyckswp_for_push,
    format_wyckswp_for_tts,
    qm_push_priority,
)
from constants.indicators import normalize_chart_tf


def _chart_tf_from_meta(trade_meta: object) -> str | None:
    """Pull the chart-TF token out of a trade alert's metadata for liveness.

    FVGREV and friends stamp ``chart_tf`` at the top level. Confirmed HTF
    reversals (LRCTAG/HTFPVTSWP) nest their whole payload under
    ``htf_mean_reversion``, so the token lives one level deeper — without this
    fallback their alerts never refresh liveness and the indicator reads stale
    despite firing all night.
    """
    if not isinstance(trade_meta, dict):
        return None
    tf = trade_meta.get("chart_tf")
    if tf is None:
        htfmr = trade_meta.get("htf_mean_reversion")
        if isinstance(htfmr, dict):
            tf = htfmr.get("chart_tf")
    return tf if isinstance(tf, str) else None


def _is_heartbeat(source: str | None, trade_meta: object) -> bool:
    return bool(source) and source.upper() == "HEARTBEAT" and isinstance(trade_meta, dict)  # type: ignore[union-attr]


async def _record_alert_observation(
    db_pool,
    source: object,
    ticker: str,
    chart_tf_raw: str | None,
    indicator: str | None = None,
) -> None:
    """Stamp (source, ticker, tf) as observed. The observed half of TV alert coverage.

    Three properties, each load-bearing:

    **`seen_at` is ARRIVAL time, never the payload's timestamp.** `_alert_seen_at` trusts
    `parsed["timestamp"]`, and `POST /alerts/send-alert` forwards an operator-supplied
    `request.timestamp` straight into `handle_trade_alert`. Attesting liveness off that
    would let a manual or replayed alert stamp any moment it liked. An observation means
    "Keryx received this now" — nothing else.

    **Record what ARRIVED, never what was expected.** No TF gate, no registry lookup. A
    wrong-chart-TF alert is the misconfiguration coverage exists to surface; dropping it
    destroys the only evidence and leaves the endpoint reporting "never seen".

    **Every source, not just registered ones.** Silence from an unregistered source is
    the failure mode that hid MES FVG for 64 days.
    """
    if not db_pool or not source or not ticker:
        return

    from repositories.alert_observations import AlertObservationsRepository

    await AlertObservationsRepository(db_pool).record(
        source=str(source),
        ticker=ticker,
        seen_at=datetime.now(timezone.utc),
        tf=normalize_chart_tf(chart_tf_raw),
        indicator=indicator,
    )


def _adjust_context_prices(parsed: dict[str, object], ticker: str) -> None:
    """Adjust prices in a parsed context alert for active rollover."""
    adj = get_active_adjustment(ticker)
    if adj is None:
        return
    offset = float(adj.offset_points)

    alert_type = parsed.get("type", "")

    if alert_type == "level" and "price" in parsed:
        parsed["price"] = float(cast(float, parsed["price"])) + offset

    elif alert_type == "levels" and "levels" in parsed:
        for _name, entry in cast(dict[str, dict[str, object]], parsed["levels"]).items():
            if "price" in entry:
                entry["price"] = float(cast(float, entry["price"])) + offset

    elif alert_type == "zone_new":
        if "top_price" in parsed:
            parsed["top_price"] = float(cast(float, parsed["top_price"])) + offset
        if "bottom_price" in parsed:
            parsed["bottom_price"] = float(cast(float, parsed["bottom_price"])) + offset


async def handle_context_alert(
    message: str,
    db_pool,
    trading_engine,
) -> ContextAlertResult:
    """
    Handle context alert (levels, zones, conditions, prices).

    CONTEXT alerts provide market data used for trade alert qualification.
    No TTS for context alerts, but PRICE alerts trigger trade monitoring
    which may announce exits.

    Args:
        message: Raw alert message from TradingView
        db_pool: Database pool
        trading_engine: Trading engine instance (only for trade monitoring, not storage)

    Returns:
        Response dict with status and type
    """
    log_debug(f"DEBUG raw message: {message}")
    parsed = parse_context_alert(message)

    if not parsed:
        return {"status": "ok", "type": "context", "error": "parse failed"}

    source = parsed.get("source", "unknown")
    ticker = parsed.get("ticker", "unknown")

    ticker = normalize_ticker(ticker)

    # Auto-adjust context alert prices for active rollover
    _adjust_context_prices(parsed, ticker)  # type: ignore[arg-type]  # TypedDict union is dict-compatible

    alert_type = parsed["type"]

    if alert_type == "price":
        price_log = cast(ParsedSingleLevelAlertDict, parsed)
        log_debug(f"Level Received: {ticker} @ {price_log.get('price')}", "📊")
    elif alert_type == "level":
        level_log = cast(ParsedSingleLevelAlertDict, parsed)
        log_debug(
            f"Level Received: {ticker} | {level_log.get('display_name', level_log.get('name', ''))} @ {level_log.get('price')}",
            "📊",
        )
    elif alert_type == "levels":
        levels_log = cast(ParsedLevelsAlertDict, parsed)
        count = len(levels_log.get("levels", {}))
        log_debug(f"Level Received: {ticker} | {count} from {source}", "📊")
    else:
        log_debug(f"Level Received: {alert_type.upper()} from {source} | {ticker}", "📊")

    if not db_pool:
        return {"status": "ok", "type": "data", "storage": "disabled"}

    context_service = ContextAlertService(db_pool)

    try:
        # RSIDIR/TRCDIR name their chart TF `timeframe`; the level sources name it
        # `chart_tf`. MA/2DVW/VPL send it on the wire but their positional parsers drop
        # it, so they key as tf='unknown' — data, not a legacy code path.
        chart_tf = parsed.get("chart_tf") or parsed.get("timeframe")
        await _record_alert_observation(
            db_pool,
            parsed.get("source"),
            ticker,
            chart_tf if isinstance(chart_tf, str) else None,
        )
    except Exception as e:  # noqa: BLE001 - coverage is best-effort, never block storage
        log_error(f"Observation record failed for context {parsed.get('source')}: {e}")

    # Directional overlays (RSIDIR, TRCDIR) → directional_states, not levels.
    if parsed["type"] == "directional":
        directional = cast(ParsedDirectionalAlertDict, parsed)
        return await context_service.store_directional_state(
            ticker=ticker,
            source=source,
            direction=directional["direction"],
            timeframe=directional.get("timeframe"),
        )

    # Handle new zone notifications (FVGNEW)
    if parsed["type"] == "zone_new":
        zone_new_parsed = cast(ParsedZoneNewAlertDict, parsed)
        return await context_service.store_zone(
            ticker=ticker,
            zone_type=zone_new_parsed["zone_type"],
            top_price=zone_new_parsed["top_price"],
            bottom_price=zone_new_parsed["bottom_price"],
            source=source,
            message=message,
            tvid=zone_new_parsed.get("tvid"),
        )

    # FVGFILL alerts are ignored — zone invalidation is handled by ZoneHealthTracker
    if parsed["type"] == "zone_fill":
        log_debug(f"Ignoring FVGFILL alert (health tracker manages invalidation): {message}")
        return {"status": "ok", "type": "zone_fill", "zone_type": "ignored"}

    if parsed["type"] == "levels":
        levels_parsed = cast(ParsedLevelsAlertDict, parsed)
        levels_dict = levels_parsed.get("levels", {})
        if source == "KDL" and len(levels_dict) == 0:
            log_warning(f"KDL alert produced 0 levels — possible format mismatch. Raw: {message}")
        return await context_service.store_levels_batch(
            ticker=ticker,
            levels=levels_dict,
            source=source,
            message=message,
            gap_metadata=levels_parsed.get("gap"),
        )

    if parsed["type"] == "level":
        level_parsed = cast(ParsedSingleLevelAlertDict, parsed)
        return await context_service.store_level(
            ticker=ticker,
            name=level_parsed["name"],
            price=level_parsed["price"],
            source=source,
            display_name=level_parsed.get("display_name"),
            message=message,
        )

    return {"status": "ok", "type": parsed["type"]}


async def _handle_indicator_level_cross(
    parsed: Mapping[str, object],
    ticker: str,
    source: str,
    message: str,
) -> dict[str, object]:
    """Ephemeral Level-Crosses notification for indicator-detected events from
    moving-averages.pine: the 5m 8/21 EMA cross (EMAX5) and the 5m 21-EMA touch-and-go
    tag (E21TAG). Unlike the native level crosses (LevelCrossSubscriber, price-vs-level),
    these arrive by webhook — so they gate on their own level_cross.* events but are NOT
    stored (no trade_alerts row) and never touch the trade path. The full spoken phrase
    rides in metadata.label (e.g. "5m golden cross" / "bullish 5m 21 EMA tag")."""
    meta = cast(dict[str, object], parsed.get("metadata") or {})
    label = meta.get("label")
    price = parsed.get("price")
    if not isinstance(label, str) or not isinstance(price, (int, float)):
        log_info(f"Skipping malformed {source} alert: {message}", "⚠️")
        return {"action": "skipped", "reason": f"malformed {source} alert"}

    event_id = INDICATOR_LEVEL_CROSS_EVENTS[source.upper()]
    tts_text = f"{label} on {ticker} at {price:.2f}"
    if await tts_enabled(event_id):
        announce(tts_text, icons="📏")
    await send_event_push(event_id, f"{ticker} {label}", tts_text)
    return {"action": "announced", "reason": f"{source} level-cross"}


async def _handle_range_bias_flip(
    parsed: Mapping[str, object],
    ticker: str,
    source: str,
    message: str,
) -> dict[str, object]:
    """Ephemeral Range-Bias flip notification from range-bias.pine (RBFLIP). The indicator
    fires one alert per sticky-range bias flip on a fixed TF set (1/3/5/15/60/120/240m); each
    TF is an independent operator toggle, so the payload's TF resolves to that TF's own
    trade_alerts.range_bias_flip_<tf>m event. Advisory: NOT stored (no trade_alerts row) and
    never touches the trade path. TF/direction ride in the payload (metadata.tf, direction)."""
    meta = cast(dict[str, object], parsed.get("metadata") or {})
    tf = meta.get("tf")
    direction = parsed.get("direction")
    price = parsed.get("price")
    if (
        not isinstance(tf, str)
        or tf not in RANGE_BIAS_FLIP_EVENTS
        or direction not in ("up", "down")
        or not isinstance(price, (int, float))
    ):
        log_info(f"Skipping malformed {source} alert: {message}", "⚠️")
        return {"action": "skipped", "reason": f"malformed {source} alert"}

    if not await range_bias_ticker_enabled("flip", ticker):
        return {"action": "skipped", "reason": f"{ticker} range-bias flips muted"}

    # Dedup: when this same flip is ALSO an aligned entry into its paired HTF range (align_htf,
    # stamped by the indicator), the RBALIGN notification already says "<tf>m flip aligned …",
    # so the standalone flip is redundant. Suppress it — but ONLY when that aligned-entry
    # notification will actually be delivered (align ticker on + its event speaks or pushes); a
    # muted align still lets the flip through so the operator isn't left with nothing.
    align_htf = meta.get("align_htf")
    if isinstance(align_htf, str) and align_htf in RANGE_BIAS_ALIGN_EVENTS:
        align_event = RANGE_BIAS_ALIGN_EVENTS[align_htf]
        align_delivered = await range_bias_ticker_enabled("align", ticker) and (
            await tts_enabled(align_event) or await push_target(align_event) is not None
        )
        if align_delivered:
            return {
                "action": "skipped",
                "reason": f"flip {tf}m subsumed by {align_htf}m aligned-entry notification",
            }

    event_id = RANGE_BIAS_FLIP_EVENTS[tf]
    side = "long" if direction == "up" else "short"
    tts_text = f"{ticker} {tf}m range bias flip {side} at {price:.2f}"
    if await tts_enabled(event_id):
        announce(tts_text, icons="📊")
    await send_event_push(event_id, f"{ticker} {tf}m range flip {side}", tts_text)
    return {"action": "announced", "reason": f"range-bias flip {tf}m"}


async def _handle_range_bias_align(
    parsed: Mapping[str, object],
    ticker: str,
    source: str,
    message: str,
) -> dict[str, object]:
    """Ephemeral Range-Bias aligned entry-flip notification from range-bias.pine (RBALIGN). The
    indicator fires one alert when an entry TF (15/10/5/3m) flips into the direction of an HTF
    range (240/120/60/30m); each HTF range is an independent operator toggle, so the payload's HTF
    resolves to that range's own trade_alerts.range_bias_align_<htf>m event. The entry TF and
    retrace depth ride in the payload for the spoken phrase. Advisory: NOT stored (no trade_alerts
    row) and never touches the trade path."""
    meta = cast(dict[str, object], parsed.get("metadata") or {})
    htf = meta.get("htf")
    entry_tf = meta.get("entry_tf")
    depth = meta.get("depth")
    direction = parsed.get("direction")
    if (
        not isinstance(htf, str)
        or htf not in RANGE_BIAS_ALIGN_EVENTS
        or not isinstance(entry_tf, str)
        or not isinstance(depth, str)
        or direction not in ("up", "down")
    ):
        log_info(f"Skipping malformed {source} alert: {message}", "⚠️")
        return {"action": "skipped", "reason": f"malformed {source} alert"}

    if not await range_bias_ticker_enabled("align", ticker):
        return {"action": "skipped", "reason": f"{ticker} range-bias aligned entries muted"}

    event_id = RANGE_BIAS_ALIGN_EVENTS[htf]
    side = "long" if direction == "up" else "short"
    tts_text = f"{ticker} {entry_tf}m flip aligned with the {htf}m {side} range at {depth} percent"
    if await tts_enabled(event_id):
        announce(tts_text, icons="⭐")
    await send_event_push(event_id, f"{ticker} {entry_tf}m aligned {side} ({htf}m range)", tts_text)
    return {"action": "announced", "reason": f"range-bias align {htf}m"}


async def _handle_value_area_tag(
    parsed: Mapping[str, object],
    ticker: str,
    source: str,
    message: str,
) -> dict[str, object]:
    """Ephemeral value-area tag notification from volume-profile-hd.pine (PDVATAG = prior-RTH VA,
    ONVATAG = prior-ON VA). The indicator fires once per session when price first tags a prior
    value-area high or low; the tagged side (vah/val) rides in the payload for the spoken phrase.
    One operator toggle per source (trade_alerts.pdvatag / trade_alerts.onvatag, via
    event_for_source). Advisory: NOT stored (no trade_alerts row) and never touches the trade
    path."""
    meta = cast(dict[str, object], parsed.get("metadata") or {})
    side = meta.get("side")
    price = parsed.get("price")
    if side not in ("vah", "val") or not isinstance(price, (int, float)):
        log_info(f"Skipping malformed {source} alert: {message}", "⚠️")
        return {"action": "skipped", "reason": f"malformed {source} alert"}

    event_id = event_for_source(source)
    area = "prior day" if source.upper() == "PDVATAG" else "overnight"
    edge = "high" if side == "vah" else "low"
    tts_text = f"{ticker} tagged the {area} value-area {edge} at {price:.2f}"
    if await tts_enabled(event_id):
        announce(tts_text, icons="📐")
    await send_event_push(event_id, f"{ticker} {area} VA {edge} tag", tts_text)
    return {"action": "announced", "reason": f"{source} value-area tag"}


async def _handle_forecast_advisory(
    parsed: Mapping[str, object],
    ticker: str,
    source: str,
    message: str,
    *,
    icons: str,
    push_label: str,
) -> dict[str, object]:
    """Ephemeral advisory-forecast notification (IBFX from key-daily-levels.pine's IB
    cockpit; VWBR from rolling-vwap.pine's VWAP-band reversal cockpit). A freeform
    probabilistic heads-up spoken verbatim from the payload LABEL — NOT a trade setup, so
    it is NOT stored (no trade_alerts row) and never touches the trade path. Gates on its
    own trade_alerts.<source> event (via event_for_source); TTS-only by default."""
    meta = cast(dict[str, object], parsed.get("metadata") or {})
    label = meta.get("label")
    if not isinstance(label, str) or not label:
        log_info(f"Skipping malformed {source} alert: {message}", "⚠️")
        return {"action": "skipped", "reason": f"malformed {source} alert"}

    event_id = event_for_source(source)
    tts_text = f"{ticker}, {label}"
    if await tts_enabled(event_id):
        announce(tts_text, icons=icons)
    await send_event_push(event_id, f"{ticker} {push_label}", tts_text)
    return {"action": "announced", "reason": f"{source} advisory"}


async def _handle_tts_only_display_alert(
    parsed: Mapping[str, object],
    ticker: str,
    source: str,
    message: str,
    icons: str,
    db_pool,
) -> dict[str, object]:
    """Companion-notification path for TTS_ONLY_DISPLAY_SOURCES (WYCKSWP, QM, 3HL, 3LH, HREV).

    Stores the alert in trade_alerts for Alerts-page visibility but with
    ``publish_event=False`` — so it NEVER publishes TradeAlertStoredEvent and
    therefore never reaches the qualifier / trade-opening path. TTS + push are
    fired directly here instead of via TradeAlertTTSSubscriber.

    TTS speaks (gated by the source's TTS pref + the night-time quiet window).
    Push is a two-part decision. The INDICATOR decides whether a fire is buzz-worthy:
    QM by TF (5m/15m no, 30m/1H/4H yes), WYCKSWP and 3HL/3LH via metadata.push (stamped
    for WYCKSWP ≥1H / 3HL/3LH ≥15m), and HREV on every fire (top-tier setup — both the
    "possible" heads-up and the confirm). The OPERATOR's Notifications priority for the
    event decides how loud: waking (P1, downgraded to a silent P0 inside the quiet
    window), all_hours (P1!, buzzes at any hour) or critical (P2). QM always pushes —
    a non-buzz TF lands silently at P0 — while the others only push when flagged.
    3HL and 3LH are distinct sources but share one operator toggle (event_for_source).
    """
    from services.pushover_service import in_quiet_window, send_push

    direction = cast("str | None", parsed.get("direction"))
    price = parsed.get("price")
    if direction not in ("bullish", "bearish") or not isinstance(price, (int, float)):
        log_info(f"Skipping malformed {source} alert: {message}", "⚠️")
        return {"action": "skipped", "reason": f"malformed {source} alert"}

    metadata = cast(dict[str, object], parsed.get("metadata") or {})
    alert_price = float(price)
    adjusted_price, original_price = adjust_alert_price(ticker, alert_price)
    if original_price is not None:
        metadata["pre_roll_price"] = original_price

    alert = TradeAlertRequest(
        ticker=ticker,
        source=source,
        message=message,
        direction=cast(Literal["bullish", "bearish"], direction),
        price=adjusted_price,
        icons=icons,
        timestamp=cast(datetime | None, parsed.get("timestamp")),
        metadata=metadata or None,
        alert_tvid=cast(str | None, parsed.get("alert_tvid")),
    )
    alert_id, is_new = await TradeAlertService(db_pool).store_trade_alert(
        alert, publish_event=False
    )
    if not is_new:
        return {"action": "duplicate", "alert_id": str(alert_id)}

    tf = cast(str | None, metadata.get("tf"))
    level = cast("float | None", metadata.get("level"))

    # `buzz` = the INDICATOR's verdict that this fire is worth a phone buzz. How loud
    # that buzz actually is (and whether it survives the quiet window) is the operator's
    # call, resolved below. push_title stays None when the source doesn't push at all.
    push_title: str | None = None
    push_body = ""
    buzz = False
    if source.upper() == "QM":
        tts_text = format_qm_for_tts(ticker, direction, tf, adjusted_price)
        tts_icon = "🔄"
        buzz = qm_push_priority(tf) > 0
        push_title, push_body = format_qm_for_push(ticker, direction, tf, adjusted_price, level)
    elif source.upper() in ("3HL", "3LH", "HREV"):
        # 3HL/3LH stamp |P1 only at the TFs the indicator flags (≥15m); HREV stamps it on
        # every fire (possible + confirmed). Both honor metadata.push identically here — the
        # "when to push" decision is made indicator-side by whether |P1 was on the wire.
        label = cast(str, metadata.get("label") or "")
        tts_text = format_successive_pivots_for_tts(ticker, direction, label, adjusted_price)
        tts_icon = "🪝" if source.upper() == "HREV" else "🪜"
        if metadata.get("push"):
            buzz = True
            push_title, push_body = format_successive_pivots_for_push(
                ticker, label, direction, tf, adjusted_price
            )
    else:
        subtype = cast(str | None, metadata.get("subtype"))
        tts_text = format_wyckswp_for_tts(ticker, direction, subtype, tf, adjusted_price)
        tts_icon = "💥"
        if metadata.get("push"):
            buzz = True
            push_title, push_body = format_wyckswp_for_push(
                ticker, direction, subtype, tf, adjusted_price
            )

    if await tts_enabled(event_for_source(source)) and not in_quiet_window():
        announce(tts_text, icons=tts_icon)

    # Only the operator's configured priority may bypass the night-time quiet downgrade.
    # Hardcoding that bypass for every P1 here is what buzzed an h-pattern at 3am.
    pushed = "none"
    if push_title is not None and (target := await push_target(event_for_source(source))):
        channel, cfg_priority, bypass = target
        priority = cfg_priority if buzz else 0
        await send_push(
            push_title,
            push_body,
            channel=channel,
            priority=priority,
            bypass_quiet_downgrade=bypass,
        )
        pushed = f"P{priority}"
    log_debug(f"Stored + announced {source} alert: {alert_id} (tf={tf}, push {pushed})")
    return {"action": "stored", "alert_id": str(alert_id)}


async def handle_trade_alert(
    message: str,
    payload,
    db_pool,
    trading_engine,
    icon_info: str = "ℹ️",
) -> dict[str, object]:
    """
    Handle trade alert - parse and store, triggering event-driven flow.

    Routes alerts to appropriate service:
    - TRADE alerts (PWR, FVGREV, BBREV) → TradeAlertService
    - Sourceless plain-text → manual-alert TTS path
    - Unrecognized non-empty source → logged and dropped (never stored)

    Event-driven flow for TRADE alerts:
        1. Parse alert message
        2. Store via TradeAlertService → publishes TradeAlertStoredEvent
        3. TradeAlertTTSSubscriber → TTS announcement
        4. AlertQualifierSubscriber → qualification → TradeAlertQualifiedEvent
        5. TradeOpeningSubscriber → trade opening decision

    Args:
        message: Raw alert message
        payload: WebhookPayload object or None (from request parsing)
        db_pool: Database pool
        trading_engine: Trading engine instance (unused - trade decisions via events)
        icon_info: Default icon for informational alerts

    Returns:
        Response dict with status and parsed data
    """
    # Parse trade alert
    parsed = parse_trade_alert(message)

    # Extract optional fields from payload
    # Handle both dict payloads (backward compatibility) and WebhookPayload Pydantic models
    if payload is not None:
        if isinstance(payload, dict):
            # Dict payload - extract all optional fields
            if payload.get("ticker"):
                parsed["ticker"] = payload["ticker"]
            if payload.get("direction"):
                parsed["direction"] = payload["direction"]
            if payload.get("price"):
                parsed["price"] = float(payload["price"])
            if payload.get("timestamp"):
                parsed["timestamp"] = payload["timestamp"]
        else:
            # WebhookPayload Pydantic model - extract timestamp if present
            if hasattr(payload, "timestamp") and payload.timestamp:
                parsed["timestamp"] = payload.timestamp

    if not parsed.get("price"):
        parsed["price"] = extract_price_from_message(message)

    parsed_ticker = parsed.get("ticker")
    source = parsed.get("source")
    icons = select_icons(message)

    # Manual TV alerts (no source) don't need a ticker — they just TTS.
    # Source-routed alerts (FVGREV, NWC, etc.) do require ticker for storage
    # and routing.
    if source and not parsed_ticker:
        log_error(f"Alert missing ticker, cannot process: {message}")
        return {
            "status": "ok",
            "parsed": parsed,
            "trade": {"action": "skipped", "reason": "missing ticker"},
        }
    ticker = normalize_ticker(str(parsed_ticker)) if parsed_ticker else ""

    result: dict[str, object] = {
        "action": "skipped",
        "reason": "no database pool",
    }

    if not db_pool:
        return {"status": "ok", "parsed": parsed, "trade": result}

    alert = None

    try:
        # Route based on alert source
        if source and source.upper() == "HEARTBEAT":
            # Liveness ping — NOT stored in trade_alerts (would pollute the feed), and
            # it short-circuits every other branch. Its coverage observation is written
            # below by _record_alert_observation (source='HEARTBEAT', indicator=PB_*),
            # which is what the coverage service reads.
            meta = cast(dict[str, object], parsed.get("metadata") or {})
            indicator_name = meta.get("indicator_name")
            if indicator_name and ticker:
                result = {"action": "heartbeat", "indicator_name": str(indicator_name)}
            else:
                result = {"action": "skipped", "reason": "heartbeat missing fields"}

        elif not source:
            # Manual TV alert (user-set price alert, no indicator source)
            log_info(f"Manual TV alert received: {message}")
            from services.pushover_service import send_push

            # A bare "P1"/"P1!"/"P2" anywhere in the message escalates the push:
            #   P1  → priority-1, silenced (P0) during the quiet-hours window.
            #   P1! → priority-1, bypasses the quiet-hours downgrade ("push it no
            #         matter what" — buzzes at night without the P2 repeat-until-ack).
            #   P2  → Pushover emergency (repeats until acknowledged).
            # Precedence P2 > P1! > P1 when more than one appears. Tokens are
            # stripped before TTS/push body so they're routing tags, not something
            # the operator has to hear or read back. "P1!" is detected/stripped
            # ahead of "P1" since it contains that substring.
            is_p2 = bool(re.search(r"\bP2\b", message, re.IGNORECASE))
            is_p1_bypass = bool(re.search(r"\bP1!", message, re.IGNORECASE))
            is_p1 = bool(re.search(r"\bP1\b", message, re.IGNORECASE))

            # Off-instrument default: a manual alert on any symbol Keryx doesn't
            # trade (not MES/MNQ/SPX) auto-escalates to P1 so the operator never
            # has to hand-tag off-instrument alerts. An explicit P2/P1! in the
            # message still wins (higher priority); a bare P1 is redundant with it.
            alert_ticker = extract_message_ticker(message)
            if alert_ticker and alert_ticker not in PRIMARY_TICKERS and not (is_p2 or is_p1_bypass):
                is_p1 = True
            clean_message = re.sub(r"\s*\bP1!\s*", " ", message, flags=re.IGNORECASE)
            clean_message = re.sub(
                r"\s*\bP[12]\b\s*", " ", clean_message, flags=re.IGNORECASE
            ).strip()

            if await tts_enabled("trade_alerts.manual"):
                announce(clean_message, icons="📌")
            # Push model: the Notifications-tab manual toggle + priority dropdown are
            # the DEFAULT for every manual alert. A P1/P1!/P2 token in the payload
            # OVERRIDES them — it always pushes at that priority, even when the toggle
            # is off (the operator typed a priority, so they mean it). With no token,
            # a manual alert pushes only when the toggle is on, at the configured
            # priority (push_target → None when off). Reversal-pending alerts
            # (FVGREV/HTFPVTSWP/LRCTAG) stay TTS-only unless explicitly tokened —
            # their pending cadence would otherwise spam the phone.
            if is_p2:
                await send_push(
                    title="P2 TV Alert",
                    message=clean_message,
                    channel="alerts",
                    priority=2,
                )
            elif is_p1_bypass:
                await send_push(
                    title="P1! TV Alert",
                    message=clean_message,
                    channel="alerts",
                    priority=1,
                    bypass_quiet_downgrade=True,
                )
            elif is_p1:
                await send_push(
                    title="P1 TV Alert",
                    message=clean_message,
                    channel="alerts",
                    priority=1,
                )
            elif (target := await push_target("trade_alerts.manual")) is not None and not (
                message.startswith("Pending ")
                and any(s in message for s in ("FVGREV", "HTFPVTSWP", "LRCTAG"))
            ):
                channel, priority, bypass = target
                await send_push(
                    title="Pending Alert" if message.startswith("Pending ") else "TV Alert",
                    message=clean_message,
                    channel=channel,
                    priority=priority,
                    bypass_quiet_downgrade=bypass,
                )
            result = {"action": "announced", "reason": "manual TV alert"}

        elif source.upper() in TTS_ONLY_DISPLAY_SOURCES:
            result = await _handle_tts_only_display_alert(
                parsed, ticker, source, message, icons, db_pool
            )

        elif source.upper() in INDICATOR_LEVEL_CROSS_SOURCES:
            result = await _handle_indicator_level_cross(parsed, ticker, source, message)

        elif source.upper() in RANGE_BIAS_FLIP_SOURCES:
            result = await _handle_range_bias_flip(parsed, ticker, source, message)

        elif source.upper() in RANGE_BIAS_ALIGN_SOURCES:
            result = await _handle_range_bias_align(parsed, ticker, source, message)

        elif source.upper() in VALUE_AREA_TAG_SOURCES:
            result = await _handle_value_area_tag(parsed, ticker, source, message)

        elif source.upper() in FORECAST_ADVISORY_SOURCES:
            _icon, _push_label = FORECAST_ADVISORY_META[source.upper()]
            result = await _handle_forecast_advisory(
                parsed, ticker, source, message, icons=_icon, push_label=_push_label
            )

        elif source.upper() in TRADE_ALERT_SOURCES:
            direction = parsed.get("direction")
            price = parsed.get("price")
            if direction and direction in ("bullish", "bearish", "neutral") and price is not None:
                ts_raw = parsed.get("timestamp")
                ts_value: datetime | None = None
                if isinstance(ts_raw, datetime):
                    ts_value = ts_raw
                elif isinstance(ts_raw, str):
                    ts_value = datetime.fromisoformat(ts_raw)

                alert_price = float(price)
                metadata_dict = (
                    cast(dict[str, object], parsed.get("metadata"))
                    if parsed.get("metadata")
                    else {}
                ) or {}
                adjusted_price, original_price = adjust_alert_price(ticker, alert_price)
                if original_price is not None:
                    metadata_dict["pre_roll_price"] = original_price
                    log_info(
                        f"Rollover adjustment: {ticker} {source} "
                        f"price {original_price:.2f}→{adjusted_price:.2f}"
                    )

                alert = TradeAlertRequest(
                    ticker=ticker,
                    source=source,
                    message=message,
                    direction=cast(Literal["bullish", "bearish"], direction),
                    price=adjusted_price,
                    icons=icons,
                    timestamp=ts_value,
                    metadata=metadata_dict if metadata_dict else None,
                    alert_tvid=parsed.get("alert_tvid"),
                    zone_tvid=parsed.get("zone_tvid"),
                )
                trade_alert_service = TradeAlertService(db_pool)
                alert_id, is_new = await trade_alert_service.store_trade_alert(alert)
                result = {
                    "action": "stored" if is_new else "duplicate",
                    "alert_id": str(alert_id),
                }
                log_debug(f"Stored {source} alert: {alert_id} (new={is_new})")
            else:
                # Malformed alert
                log_info(f"Skipping malformed {source} alert: {message}", "⚠️")
                result = {"action": "skipped", "reason": f"malformed {source} alert"}

        else:
            # A non-empty source that matched none of the branches above. The webhook
            # routes it here only when the API's TRADE_ALERT_SOURCES drifts from shared's
            # (the FVGCBO incident). Log loudly and drop — never silently store it (the
            # old proximity → level_alerts path is gone). test_api_trade_sources_match_shared
            # guards against the drift; this is defense-in-depth.
            log_warning(f"Dropping alert with unrecognized source {source!r}: {message}", "⚠️")
            result = {"action": "skipped", "reason": f"unrecognized source {source}"}

    except Exception as e:  # noqa: BLE001 - webhook handler must not crash
        error_msg = f"Failed to store alert: {e}"
        log_error(error_msg)
        if alert:
            log_error(f"Alert data: {alert}")

        result = {"action": "error", "reason": str(e)}

    try:
        # Runs after every branch above, HEARTBEAT included — so one call covers both
        # the trade sources and the daily pings. `indicator` is the identity of a
        # heartbeat observation (every one carries source='HEARTBEAT'); it is '' for
        # everything else.
        trade_meta = parsed.get("metadata")
        indicator = (
            trade_meta.get("indicator_name")  # type: ignore[union-attr]
            if _is_heartbeat(source, trade_meta)
            else None
        )
        await _record_alert_observation(
            db_pool,
            source,
            ticker,
            _chart_tf_from_meta(trade_meta),
            indicator=str(indicator) if indicator else None,
        )
    except Exception as e:  # noqa: BLE001 - coverage is best-effort, never block storage
        log_error(f"Observation record failed for trade {source}: {e}")

    return {"status": "ok", "parsed": parsed, "trade": result}
