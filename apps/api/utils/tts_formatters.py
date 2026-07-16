"""
TTS Formatting Utilities

Formats trade information for text-to-speech announcements.
This module is a pure formatter - no database access.
"""

from datetime import datetime

from domain.types import TradeRow
from utils.indicators import WickAlert
from utils.instruments import get_trade_pnl_dollars


def format_wick_alert_for_tts(a: WickAlert) -> str:
    """Spoken phrasing for an hourly wick alert."""
    rejection = "rejection of lows" if a.side == "lower" else "rejection of highs"
    return (
        f"MNQ one hour candle closed with a {a.wick_points:.0f} point "
        f"{a.side} wick — {rejection}, {a.bias}."
    )


def format_wick_alert_for_push(a: WickAlert) -> tuple[str, str]:
    """(title, body) for the Pushover notification."""
    title = f"MNQ {a.side} wick {a.wick_points:.0f} pts ({a.bias})"
    body = (
        f"1H candle: O {a.open:.0f}  H {a.high:.0f}  L {a.low:.0f}  C {a.close:.0f}\n"
        f"{a.side.capitalize()} wick {a.wick_points:.0f} pts"
    )
    return title, body


# WYCKSWP (wyckoff-spring-upthrust.pine) — companion notification source.
# Always pushed at P0 (operator preference: spoken via TTS, never an Apple-Watch
# buzz). The detecting TF rides in the payload JSON (`tf`) for the spoken phrase.

# Detecting TF → spoken form (TTS) and short label (push title).
_WYCKSWP_TF_SPOKEN: dict[str, str] = {
    "5": "five minute",
    "15": "fifteen minute",
    "30": "thirty minute",
    "60": "one hour",
    "240": "four hour",
}
_TF_LABEL: dict[str, str] = {
    "1": "1m",
    "5": "5m",
    "15": "15m",
    "30": "30m",
    "60": "1H",
    "240": "4H",
}


def _wyckswp_formation(subtype: str | None, is_bullish: bool) -> tuple[str, str]:
    """(spoken, title) for a WYCKSWP formation. `terminal`/`st` are
    direction-disambiguated (a terminal is a shakeout on the long side, an
    upthrust on the short side)."""
    sub = (subtype or "").lower()
    if sub == "spring":
        return "spring", "Spring"
    if sub == "upthrust":
        return "upthrust", "Upthrust"
    if sub == "terminal":
        return (
            ("terminal shakeout", "Terminal Shakeout")
            if is_bullish
            else (
                "terminal upthrust",
                "Terminal Upthrust",
            )
        )
    if sub == "st":
        return ("spring test", "Spring Test") if is_bullish else ("upthrust test", "Upthrust Test")
    return (sub or "reversal"), (sub.title() if sub else "Reversal")


def _spoken_ticker(ticker: str) -> str:
    """Strip the continuous-contract suffix for speech: "MNQ1!" -> "MNQ",
    "MES2!" -> "MES". Clean tickers pass through unchanged."""
    if ticker.endswith("!"):
        return ticker.rstrip("!").rstrip("0123456789") or ticker
    return ticker


def format_wyckswp_for_tts(
    ticker: str, direction: str | None, subtype: str | None, tf: str | None, price: float | None
) -> str:
    """Spoken phrase for a WYCKSWP spring/upthrust:
    "{ticker} {tf-spoken} {Bullish|Bearish} {formation} at {price}." e.g.
    "MNQ one hour Bearish upthrust at 25490.00." The TF clause is dropped when the
    timeframe is unknown; the price clause when price is missing. Multi-TF sources
    always carry ticker + TF + price in the spoken phrase (owner rule)."""
    is_bullish = direction in ("long", "bullish")
    bias = "Bullish" if is_bullish else "Bearish"
    spoken, _ = _wyckswp_formation(subtype, is_bullish)
    tf_spoken = _WYCKSWP_TF_SPOKEN.get(tf or "")
    tf_clause = f"{tf_spoken} " if tf_spoken else ""
    price_clause = f" at {price:.2f}" if price is not None else ""
    return f"{_spoken_ticker(ticker)} {tf_clause}{bias} {spoken}{price_clause}."


def format_wyckswp_for_push(
    ticker: str, direction: str | None, subtype: str | None, tf: str | None, price: float | None
) -> tuple[str, str]:
    """(title, body) for the WYCKSWP Pushover notification. Title "{Formation} {TF} —
    {ticker}"; body is the spoken phrase. Fired only for the higher timeframes the
    indicator flags for push (≥1H)."""
    is_bullish = direction in ("long", "bullish")
    _, formation = _wyckswp_formation(subtype, is_bullish)
    tf_label = _TF_LABEL.get(tf or "")
    title = f"{formation} {tf_label} — {ticker}" if tf_label else f"{formation} — {ticker}"
    return title, format_wyckswp_for_tts(ticker, direction, subtype, tf, price)


def format_nwc_for_push(
    ticker: str, label: str, direction: str | None, tf: str | None, price: float | None
) -> tuple[str, str]:
    """(title, body) for an NWC ("noteworthy candle") push. Title "{ticker} {label}
    ({TF})"; body "{Direction} at {price}". Fired only for the TFs the indicator flags
    for push (≥15m)."""
    tf_label = _TF_LABEL.get(tf or "")
    title = f"{ticker} {label} ({tf_label})" if tf_label else f"{ticker} {label}"
    dir_label = {"bullish": "Bullish", "bearish": "Bearish", "neutral": "Neutral"}.get(
        direction or "", ""
    )
    price_clause = f" at {price:.2f}" if price is not None else ""
    return title, f"{dir_label}{price_clause}".strip()


# QM (quasimodo.pine) — companion notification source on the same TTS-only path
# as WYCKSWP. Unlike WYCKSWP (TTS-only, no push), QM still pushes at a per-TF
# priority (5m/15m = 0 normal, 30m/1H/4H = 1 high) and reuses the shared TF
# spoken/label maps. Spoken phrase is deliberately minimal — direction +
# "Quasimodo" + TF; the qm/deep subtype and break/retrace trigger stay in the
# stored payload for analysis, not in the notification (owner decision).
QM_PUSH_PRIORITY: dict[str, int] = {"5": 0, "15": 0, "30": 1, "60": 1, "240": 1}


def qm_push_priority(tf: str | None) -> int:
    """Pushover priority for a QM alert by its detecting timeframe.
    5m/15m → 0 (normal); 30m/1H/4H → 1 (high). Unknown/missing TF → 0."""
    return QM_PUSH_PRIORITY.get(tf or "", 0)


def format_qm_for_tts(
    ticker: str, direction: str | None, tf: str | None, price: float | None
) -> str:
    """Spoken phrase for a QM (quasimodo) reversal:
    "{ticker} {tf-spoken} {Bullish|Bearish} Quasimodo at {price}." e.g.
    "MNQ fifteen minute Bearish Quasimodo at 25490.00." The TF clause is dropped
    when the timeframe is unknown; the price clause when price is missing. Multi-TF
    sources always carry ticker + TF + price in the spoken phrase (owner rule)."""
    bias = "Bullish" if direction in ("long", "bullish") else "Bearish"
    tf_spoken = _WYCKSWP_TF_SPOKEN.get(tf or "")
    tf_clause = f"{tf_spoken} " if tf_spoken else ""
    price_clause = f" at {price:.2f}" if price is not None else ""
    return f"{_spoken_ticker(ticker)} {tf_clause}{bias} Quasimodo{price_clause}."


def format_qm_for_push(
    ticker: str,
    direction: str | None,
    tf: str | None,
    price: float | None,
    level: float | None,
) -> tuple[str, str]:
    """(title, body) for the QM Pushover notification. Title "Quasimodo {TF} —
    {ticker}"; body is the spoken phrase plus the QM (left-shoulder) level."""
    tf_label = _TF_LABEL.get(tf or "")
    title = f"Quasimodo {tf_label} — {ticker}" if tf_label else f"Quasimodo — {ticker}"
    body = format_qm_for_tts(ticker, direction, tf, price)
    if level is not None:
        body = f"{body} Level {level:.2f}."
    return title, body


# 3HL / 3LH (pivot-tracker.pine) — successive-pivot heads-up on the same TTS-only
# companion path as WYCKSWP/QM. The source token IS the pattern; both share one
# operator toggle. Speaks the payload LABEL ("3 higher lows") and pushes only for
# the TFs the indicator flags (≥15m, metadata.push).
def format_successive_pivots_for_tts(
    ticker: str, direction: str | None, label: str, price: float | None
) -> str:
    """Spoken phrase for a 3HL/3LH run: direction + the payload LABEL + ticker +
    price, e.g. "Bullish 3 higher lows at MNQ 20150." The price clause is dropped
    when price is missing."""
    dir_token = f"{direction} " if direction else ""
    spoken = f"{dir_token}{label}".strip()
    spoken = spoken[:1].upper() + spoken[1:]
    price_clause = f" {int(price)}" if price is not None else ""
    return f"{spoken} at {_spoken_ticker(ticker)}{price_clause}."


def format_successive_pivots_for_push(
    ticker: str, label: str, direction: str | None, tf: str | None, price: float | None
) -> tuple[str, str]:
    """(title, body) for a 3HL/3LH push. Title "{ticker} {label} ({TF}m)"; body
    "{Direction} at {price}". Fired only for the TFs the indicator flags (≥15m)."""
    title = f"{ticker} {label} ({tf}m)" if tf else f"{ticker} {label}"
    dir_label = {"bullish": "Bullish", "bearish": "Bearish", "neutral": "Neutral"}.get(
        direction or "", ""
    )
    price_clause = f" at {price:.2f}" if price is not None else ""
    return title, f"{dir_label}{price_clause}".strip()


_SOURCE_NAMES: dict[str, str] = {
    "FVGREV": "FVG reversal",
    "BBREV_CROSS": "B B reversal",
    "BBREV_SPX": "SPX options signal",
    "SPX_0DTE_REV_CROSS": "SPX options crossover",
    "SPX_0DTE_REV_DIV": "SPX options divergence",
    "LRCTAG": "channel tag",
    "HTFPVTSWP": "high timeframe pivot sweep",
}

# Full colon-separated reasons are checked first, then base reason as fallback
_SKIP_REASON_SPEECH: dict[str, str] = {
    "extended_hours_pre_on_skipped": "Pre-Overnight Session",
    "outside_allowed_window": "outside its allowed trading window",
    "max_contracts_reached": "maximum open contracts reached",
    "max_trades": "maximum open trades reached",
    "alert_type_disabled": "alert type disabled",
    "alert_ticker_mismatch": "ticker mismatch",
    "daily_loss_limit_reached": "daily loss limit reached",
}

# Gate rejections say "blocked" (red badge in UI); early rejections say "ignored" (gray badge).
# Matches frontend logic: qualificationDetails.action === 'skip' → Blocked, else → Ignored.
_GATE_REASONS: frozenset[str] = frozenset(
    {
        "bb_pctb_trend",
    }
)


def format_trade_alert_for_tts(
    source: str,
    ticker: str,
    direction: str | None,
    price: float | None,
    message: str,
) -> str:
    """Format a trade alert for TTS. Converts structured fields to natural speech.

    Args:
        source: Alert source code (FVGREV, BBREV_CROSS, NWC, etc.)
        ticker: Instrument ticker
        direction: bullish/bearish or None
        price: Alert price or None
        message: Raw pipe-delimited message
    """
    # NWC ("noteworthy candle") speaks "{ticker} {Direction} {phrase} at {price}"
    # — ticker first, then the direction-prefixed phrase, then price (the standard
    # {ticker} {message} at {price} shape). The phrase comes from the payload LABEL
    # field (field 5 of NWC|TVID|TICKER|SUBTYPE|DIR|LABEL|O|H|L|C), so a new
    # formation needs no code change here.
    direction_token = f"{direction} " if direction else ""
    spoken: str | None = None
    if source == "NWC":
        parts = message.split("|")
        label = parts[5].strip() if len(parts) > 5 else ""
        spoken = f"{direction_token}{label}".strip()
    if spoken is not None:
        spoken = spoken[:1].upper() + spoken[1:]
        price_str = f" at {int(price)}" if price is not None else ""
        return f"{ticker} {spoken}{price_str}."

    name = _SOURCE_NAMES.get(source) or source

    # Build the sentence
    dir_str = f" {direction}" if direction else ""
    price_str = f" at {int(price)}" if price is not None else ""
    return f"{ticker}{dir_str} {name}{price_str}"


def format_qualification_result_for_tts(
    source: str,
    direction: str | None,
    reason: str,
    qualified: bool,
) -> str:
    """Format qualification result for TTS announcement.

    Args:
        source: Alert source code (FVGREV, BBREV_CROSS, PWR, etc.)
        direction: bullish/bearish or None
        reason: Skip reason code (e.g. "outside_allowed_window:09:15") or empty
        qualified: True if alert qualified, False if blocked
    """
    name = _SOURCE_NAMES.get(source, source)
    dir_str = f" {direction}" if direction else ""

    if qualified:
        return f"{name}{dir_str} trade alert qualified."

    # Check full reason first (e.g. "bb_pctb_trend:..."), then base
    base_reason = reason.split(":")[0] if reason else "unknown"
    spoken = _SKIP_REASON_SPEECH.get(reason) or _SKIP_REASON_SPEECH.get(base_reason, base_reason)
    verb = "blocked" if base_reason in _GATE_REASONS else "ignored"
    return f"{name}{dir_str} trade alert {verb}. {spoken.capitalize()}."


def _direction_for_speech(direction: str | None) -> str:
    """Normalize alert/trade direction to "long" / "short" for TTS.

    Trade rows store "long"/"short" (post-normalization), but alert events
    carry "bullish"/"bearish". TTS always says long/short for the operator —
    the indicator vocabulary stays in logs and the UI, not the spoken stream.
    """
    if direction in ("bullish", "long"):
        return "long"
    if direction in ("bearish", "short"):
        return "short"
    return direction or ""


def format_pending_trade_for_tts(ticker: str, direction: str, limit_price: float) -> str:
    """Format pending (limit order) trade for TTS announcement."""
    return f"Pending {ticker} {_direction_for_speech(direction)} order at {int(limit_price)}"


def format_trade_open_for_tts(trade: TradeRow, alert_source: str | None = None) -> str:
    """
    Format trade open for TTS announcement.

    Args:
        trade: Trade dict with keys: ticker, direction, entry_price
        alert_source: Optional alert source code (FVGREV, BBREV_CROSS, PWR, etc.)

    Returns:
        TTS-friendly string like "Opened MNQ short for FVG reversal at 25400."
    """
    ticker = trade.get("contract_ticker") or trade.get("ticker", "futures")
    direction = _direction_for_speech(trade.get("direction", ""))
    entry_price = trade.get("entry_price", 0)
    source_text = ""
    if alert_source:
        name = _SOURCE_NAMES.get(alert_source, alert_source)
        source_text = f" for {name}"
    return f"Opened {ticker} {direction}{source_text} at {int(entry_price)}."


def aligned_candle_close_timeframes(now_utc: datetime) -> list[str]:
    """Given a UTC time on a 5m boundary, return the list of timeframes whose
    candle is also closing at that moment.

    Always includes "5m" (callers only invoke this on 5m boundaries). Adds:
      - "15m" when minute % 15 == 0
      - "1H"  when minute == 0
      - "4H"  when minute == 0 AND hour % 4 == 0

    Aligned to UTC so the boundaries match TradingView's default higher-TF
    alignment for futures (UTC midnight anchors).
    """
    tfs = ["5m"]
    if now_utc.minute % 15 == 0:
        tfs.append("15m")
    if now_utc.minute == 0:
        tfs.append("1H")
        if now_utc.hour % 4 == 0:
            tfs.append("4H")
    return tfs


def format_candle_close_narrative_for_tts(timeframes: list[str]) -> str:
    """Format the candle-close narrative TTS message.

    Bare numbers, with the unit ("minute" or "hour") said once at the end —
    so the listener hears "5, 15 and 1 hour candles" rather than the cluttered
    "5m, 15m, 1H candle". The unit follows the largest TF in the set: any hour
    TF present → "hour"; otherwise → "minute". Singular/plural agrees with
    the count of TFs.

    Examples:
      - ["5m"]                  → "5 minute candle is closing, …"
      - ["5m","15m"]            → "5 and 15 minute candles are closing, …"
      - ["5m","15m","1H"]       → "5, 15 and 1 hour candles are closing, …"
      - ["5m","15m","1H","4H"]  → "5, 15, 1 and 4 hour candles are closing, …"
    """
    if not timeframes:
        raise ValueError("at least one timeframe required")

    has_hour = False
    speech_numbers: list[str] = []
    for tf in timeframes:
        if tf.endswith("H"):
            speech_numbers.append(tf[:-1])
            has_hour = True
        elif tf.endswith("m"):
            speech_numbers.append(tf[:-1])
        else:
            speech_numbers.append(tf)

    if len(speech_numbers) == 1:
        nums = speech_numbers[0]
    elif len(speech_numbers) == 2:
        nums = f"{speech_numbers[0]} and {speech_numbers[1]}"
    else:
        nums = ", ".join(speech_numbers[:-1]) + f" and {speech_numbers[-1]}"

    unit = "hour" if has_hour else "minute"
    noun = "candles are" if len(speech_numbers) > 1 else "candle is"

    return f"{nums} {unit} {noun} closing, update your narrative, using levels as checkpoints."


def _speak_time(hhmm: str | None) -> str:
    """Render a regex-validated "HH:MM" PT time for speech, dropping the leading
    zero hour so Polly says "7:30" not "zero seven thirty"."""
    if not hhmm or ":" not in hhmm:
        return hhmm or ""
    hh, mm = hhmm.split(":", 1)
    return f"{int(hh)}:{mm}"


def _approval_reason_phrase(reasons: list[str] | None, window_end: str | None) -> str:
    """Render approval reason codes into a spoken phrase.

    Codes: "window" (approval_window), "bias" (directional_bias),
    "gated" (indicator). Reasons can stack — joined with "and".
    """
    if not reasons:
        return ""
    phrases: list[str] = []
    for r in reasons:
        if r == "window":
            phrases.append(
                f"the approval window until {_speak_time(window_end)} Pacific"
                if window_end
                else "the approval window"
            )
        elif r == "bias":
            phrases.append("directional bias")
        elif r == "gated":
            phrases.append("indicator gating")
    if not phrases:
        return ""
    if len(phrases) == 1:
        return phrases[0]
    if len(phrases) == 2:
        return f"{phrases[0]} and {phrases[1]}"
    return ", ".join(phrases[:-1]) + f", and {phrases[-1]}"


def format_pending_approval_trade_for_tts(
    trade: TradeRow,
    alert_source: str | None = None,
    approval_reasons: list[str] | None = None,
    approval_window_end: str | None = None,
) -> str:
    """
    Format approval-required pending trade for TTS.

    Emitted when a qualified trade alert is held for operator approval — the
    trade row is created in pending_approval and the operator must approve
    before it goes to the broker. The TTS deliberately differs from the normal
    "Opened ..." phrasing so the operator hears that action is required, and
    names *why* (approval window, directional bias, and/or indicator gating).

    Returns:
        e.g. "Pending MNQ short for FVG reversal at 21450. Approval required:
        the approval window until 7:30 Pacific and directional bias."
    """
    ticker = trade.get("contract_ticker") or trade.get("ticker", "futures")
    direction = _direction_for_speech(trade.get("direction", ""))
    raw_lp = trade.get("limit_price")
    raw_ep = trade.get("entry_price")
    src = raw_lp if raw_lp is not None else (raw_ep or 0)
    try:
        limit_price = int(float(src))
    except (TypeError, ValueError):
        limit_price = 0
    source_text = ""
    if alert_source:
        name = _SOURCE_NAMES.get(alert_source, alert_source)
        source_text = f" for {name}"
    base = f"Pending {ticker} {direction}{source_text} at {limit_price}."
    reason_phrase = _approval_reason_phrase(approval_reasons, approval_window_end)
    if reason_phrase:
        return f"{base} Approval required: {reason_phrase}."
    return f"{base} Approval is required."


def format_directional_bias_block_for_tts(
    ticker: str, direction: str | None, source: str | None = None
) -> str:
    """Spoken heads-up when directional bias blocks a would-be trade.

    Reminds the operator the setting is on and a trade would have opened, so
    they can turn it off if their read has changed.

    Returns:
        e.g. "Blocked MNQ short for FVG reversal. Directional bias is on."
    """
    side = _direction_for_speech(direction)
    source_text = ""
    if source:
        source_text = f" for {_SOURCE_NAMES.get(source, source)}"
    return f"Blocked {ticker} {side}{source_text}. Directional bias is on."


def format_directional_bias_block_for_push(
    ticker: str, direction: str | None, source: str | None = None
) -> str:
    """Push-notification body for a directional-bias block."""
    side = _direction_for_speech(direction)
    src_name = _SOURCE_NAMES.get(source, source) if source else "?"
    return (
        f"{ticker} {side} ({src_name}) blocked — a trade would have opened. "
        "Turn off directional bias if your read has changed."
    )


def format_partial_close_for_tts(
    ticker: str,
    direction: str,
    quantity: int,
    remaining_quantity: int,
    exit_reason: str,
    pnl_points: float,
    pnl_dollars: float,
) -> str:
    """
    Format partial close (take-profit target exit) for TTS announcement.

    Returns:
        TTS-friendly string like "Closed 2 contracts MES long at target.
        7 points. 70 dollar profit. 3 remaining."
    """
    pnl_word = "profit" if pnl_dollars >= 0 else "loss"

    reason_text = exit_reason

    return (
        f"Closed {quantity} contracts {ticker} {direction} at {reason_text}. "
        f"{abs(pnl_points):.1f} points. "
        f"{abs(pnl_dollars):.0f} dollar {pnl_word}. "
        f"{remaining_quantity} remaining."
    )


def format_trade_close_for_tts(trade: TradeRow) -> str:
    """
    Format trade close for TTS announcement.

    Args:
        trade: Trade dict with keys: ticker, direction, exit_reason,
               pnl_points, entry_price, exit_price

    Returns:
        TTS-friendly string
    """
    pnl_amount = get_trade_pnl_dollars(trade)
    pnl_word = "profit" if pnl_amount >= 0 else "loss"

    reason_map = {
        "target": "target hit",
        "stop_loss": "stop loss",
        "tighten_on_in_profit": "tighten on in-profit",
        "tighten_on_tp": "tighten on TP",
        "tp:remainder": "remainder take profit",
        "tp:custom": "custom take profit",
        "pre_on_flat": "pre-ON flat",
        "friday_flat": "friday flat",
        "close_eod_due_to_margin_reqts": "overnight margin trim",
        "settlement": "settlement",
        "direction_change": "direction change",
        "manual": "manually closed",
        "price_target": "price target hit",
        "price_stop": "price stop loss",
    }
    # exit_reason is injected into the trade dict by trade_service.close_trade()
    # (not part of TradeRow TypedDict since column was dropped)
    exit_reason = str(trade.get("exit_reason") or "closed")
    reason_text = reason_map.get(exit_reason, exit_reason)
    # Handle tp:{level} format
    if exit_reason.startswith("tp:") and exit_reason not in reason_map:
        reason_text = "take profit"

    ticker = trade.get("contract_ticker") or trade.get("ticker", "futures")
    direction = trade.get("direction", "")

    # Always show points and dollars (percentage is misleading for leveraged instruments)
    entry_price = float(trade.get("entry_price", 0) or 0)
    exit_price = float(trade.get("exit_price", 0) or 0)
    points = abs(exit_price - entry_price)

    return (
        f"Closed {ticker} {direction}. "
        f"{reason_text}. "
        f"{points:.1f} points. "
        f"{abs(pnl_amount):.0f} dollar {pnl_word}."
    )
