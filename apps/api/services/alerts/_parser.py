"""
Alert Parser - Private module for parsing TradingView alerts

Parses incoming TradingView webhook alerts:
- Context alerts (pipe-delimited): KDL|..., VPL|..., MA|..., SUP|..., RES|..., etc.
- Trade alerts (pipe-delimited): NWC|..., FVGREV|..., BBREV_CROSS|..., etc.

Alert Categories:
- TRADE: FVGREV, BBREV_CROSS (actionable, may trigger trades); NWC + others TTS-only.
  A sourceless plain-text message also parses to source=None here and is announced via
  the manual-alert TTS path (never assigned a source — that's what shunted rolling-vwap
  "approaching" alerts into the old, now-removed proximity store).
- CONTEXT: KDL, VPL, MA, RVW, DVW, PRICE, SUP, RES, SUPFILL, RESFILL (market data)

Context Alert Prefixes:
- KDL: Key Daily Levels (prior day OHLC, overnight H/L, etc.)
- VPL: Volume Profile Levels (POC, VAH, VAL)
- MA:  Moving Averages (EMAs, SMAs at various timeframes)
- RVW: Rolling VWAP (daily, weekly, monthly, quarterly, yearly)
- 2DVW: 2-Day VWAP
- SUP: S/R consolidation zone (support - breakout up)
- RES: S/R consolidation zone (resistance - breakout down)
"""

import json
import re
from typing import Callable, Optional, cast

from constants.alert_sources import (
    DIRECTIONAL_STATE_SOURCES,
    FORECAST_ADVISORY_SOURCES,
    INDICATOR_LEVEL_CROSS_SOURCES,
    RANGE_BIAS_ALIGN_SOURCES,
    RANGE_BIAS_FLIP_SOURCES,
    TRADE_ALERT_SOURCES,
    TTS_ONLY_DISPLAY_SOURCES,
    VALUE_AREA_TAG_SOURCES,
)
from domain.types import (
    GapMetadataDict,
    HTFMeanReversionMetadataDict,
    LevelPriceEntryDict,
    ParsedContextAlertResult,
    ParsedDirectionalAlertDict,
    ParsedLevelsAlertDict,
    ParsedPriceAlertDict,
    ParsedSingleLevelAlertDict,
    ParsedTradeAlertDict,
    TradeAlertMetadataDict,
    ParsedZoneFillAlertDict,
    ParsedZoneNewAlertDict,
)
from utils.instruments import round_price_for_ticker
from utils.logger import log_debug, log_warning
from utils.ticker import normalize_ticker

# TVID detection regex: exactly 6 digits
# TVID widths: 6 = legacy intraday-seconds (existing backfill CSVs + the "000000"
# no-tvid sentinel); 10 = date-time TVID yyMMddHHmm — both zone AND alert (PBUtilsLib
# v55+), distinguished by payload position not width; 12 = transitional alert
# yyMMddHHmmss from the brief v54 window, still tolerated. Exact widths (not \d{6,12})
# so a 7/8/9/11-digit field is still rejected as not-a-tvid.
_TVID_RE = re.compile(r"^(\d{6}|\d{10}|\d{12})$")
# TF tokens in alert payloads. Two forms coexist: the chartTfLabel form
# ("1m"/"5m"/"1H"/"4H") and the bare timeframe.period form ("1"/"5"/"60"/"240",
# plus "D"/"W"/"M") that fvg/lrc/pivot-tracker are standardizing on. Accept both
# so _opt_tf doesn't drop chart_tf when an indicator emits the raw period.
_TF_RE = re.compile(r"^(\d+[smhHdDwW]?|[DWM])$")


def _opt_tf(p: list[str], idx: int) -> str | None:
    return p[idx] if len(p) > idx and _TF_RE.match(p[idx]) else None


# Index of the optional chart-TF field in the confirmed reversal payload, by
# source. Both shapes share p[0..7]; LRCTAG then carries
# (slope_dir, side, htf, chart_tf, run), HTFPVTSWP carries (swept, htf, chart_tf, run).
_CONFIRMED_CHART_TF_IDX = {"LRCTAG": 11, "HTFPVTSWP": 10}


def _is_confirmed_reversal(p: list[str]) -> bool:
    """The `rev` literal at p[3] discriminates a confirmed in-Pine reversal
    payload from the raw tag/sweep. Shared by LRCTAG and HTFPVTSWP."""
    return len(p) > 3 and p[3] == "rev"


def _parse_confirmed_reversal(
    result: ParsedTradeAlertDict, p: list[str], tvid: str, source: str
) -> ParsedTradeAlertDict:
    """Parse a confirmed reversal payload (the `rev` discriminator at p[3]).

    Shared by LRCTAG and HTFPVTSWP — both indicators confirm the reversal
    in-Pine (EMA-2/2) and emit the same leading shape, differing only in the
    tail: LRCTAG carries (slope_dir, side); HTFPVTSWP carries (swept_price).

        <SRC>|<tvid>|<ticker>|<dir>|<entry>|rev|<extreme>|<near>|<far>|<ts>|...

    The confirmed reversal is the trade-opening payload (the raw tag/sweep
    stays TTS-only). It carries the synthetic-zone geometry Keryx needs to
    resolve the bracket — near/far edges (SL = far ∓ sl_pad, sl_pad a Keryx
    per-source exit setting), entry, extreme — under `metadata.htfmr`.
    """
    result["direction"] = p[1].lower()
    result["pattern_type"] = "reversal"
    try:
        result["price"] = float(p[2])
    except (ValueError, TypeError):
        pass
    try:
        meta: HTFMeanReversionMetadataDict = {
            "origin_source": source,
            "confirmed_reversal": True,
            "alert_price": float(p[2]),
            "extreme": float(p[4]),
            "near_edge": float(p[5]),
            "far_edge": float(p[6]),
            "confirm_time": p[7],
        }
        if source == "LRCTAG":
            meta["slope_dir"] = p[8]
            meta["side"] = p[9]
        else:
            meta["swept_price"] = float(p[8])
            meta["side"] = "upper" if result["direction"] == "bearish" else "lower"
        if chart_tf := _opt_tf(p, _CONFIRMED_CHART_TF_IDX[source]):
            meta["chart_tf"] = chart_tf
        if tvid != "000000":
            meta["tvid"] = tvid
        result["metadata"] = {"htf_mean_reversion": meta}
    except (ValueError, TypeError, IndexError):
        log_warning(f"{source} confirmed-reversal parse error from {p}")
    return result


def _pop_trailing_json(p: list[str]) -> tuple[list[str], dict[str, object]]:
    """Pop a trailing JSON metadata blob off a pipe-split payload.

    fvg.pine appends one self-describing ``{…}`` field (the pure-detector gate
    inputs / Excel-reporting keys) as the LAST pipe segment of FVGREV + FVGCBO
    payloads. JSON contains no ``|`` so it survives the split intact. Returns the
    payload WITHOUT the JSON field plus the parsed dict (``{}`` when absent), so
    positional parsing of the core fields is unaffected and pre-JSON payloads
    still parse.
    """
    if p and p[-1].strip().startswith("{"):
        try:
            return p[:-1], json.loads(p[-1])
        except (ValueError, TypeError):
            log_warning(f"trailing-JSON parse error from {p[-1]!r}")
    return p, {}


def _detect_tvid(parts: list[str]) -> tuple[str, list[str]]:
    """Detect and extract TVID from pipe-delimited alert parts.

    If parts[1] is a TVID (6/10/12-digit number, per _TVID_RE), return it and shift
    remaining parts. Otherwise return '000000' and leave parts unchanged.

    Args:
        parts: Split alert message (parts[0] is source, parts[1] may be TVID or ticker).

    Returns:
        (tvid, remaining_parts) where remaining_parts starts after source (and TVID if present).
    """
    if len(parts) >= 3 and _TVID_RE.match(parts[1]):
        return parts[1], parts[2:]
    return "000000", parts[1:]


# Level name mappings (indicators now send full names, but keep "price" mapping)
DEFAULT_LEVEL_NAMES = {
    "price": "current_price",
}

# Display names for MA levels
MA_DISPLAY_NAMES = {
    "1m50SMA": "1m 50 SMA",
    "1m200SMA": "1m 200 SMA",
    "5m8EMA": "5m 8 EMA",
    "5m21EMA": "5m 21 EMA",
    "15m800EMA": "15m 800 EMA",
    "15m150SMA": "15m 150 SMA",
    "D5SMA": "Daily 5 SMA",
    "D8EMA": "Daily 8 EMA",
    "D21EMA": "Daily 21 EMA",
    "D50SMA": "Daily 50 SMA",
    "D200SMA": "Daily 200 SMA",
}

# Display names for RVW (Rolling VWAP) batched level keys — centerline + ±1σ bands.
# The webhook sends the centerline (rvw_d) and the +1σ band (rvw_d_u1); the −1σ
# band (rvw_d_l1) is mirrored in Keryx via _add_vwap_mirror_bands.
RVW_DISPLAY_NAMES = {
    "rvw_d": "Daily VWAP",
    "rvw_d_u1": "Daily VWAP +1σ",
    "rvw_d_l1": "Daily VWAP -1σ",
    "rvw_dalt": "Daily VWAP (15:00)",
    "rvw_dalt_u1": "Daily VWAP (15:00) +1σ",
    "rvw_dalt_l1": "Daily VWAP (15:00) -1σ",
    "rvw_w": "Weekly VWAP",
    "rvw_w_u1": "Weekly VWAP +1σ",
    "rvw_w_l1": "Weekly VWAP -1σ",
    "rvw_m": "Monthly VWAP",
    "rvw_m_u1": "Monthly VWAP +1σ",
    "rvw_m_l1": "Monthly VWAP -1σ",
    "rvw_q": "Quarterly VWAP",
    "rvw_q_u1": "Quarterly VWAP +1σ",
    "rvw_q_l1": "Quarterly VWAP -1σ",
    "rvw_y": "Yearly VWAP",
    "rvw_y_u1": "Yearly VWAP +1σ",
    "rvw_y_l1": "Yearly VWAP -1σ",
}

# Display names for KDL (Key Daily Levels)
KDL_DISPLAY_NAMES = {
    "settlement": "Settlement",
    "prior_close": "Prior Close",
    "prior_rth_close": "Prior RTH Close",
    "prior_rth_high": "Prior RTH High",
    "prior_rth_low": "Prior RTH Low",
    "prior_halfback": "Prior Halfback",
    "prior_rth_open": "Prior RTH Open",
    "on_high": "Overnight High",
    "on_low": "Overnight Low",
    "on_halfback": "Overnight Halfback",
    "developing_halfback": "Developing Halfback",
    "rth_high": "RTH High",
    "rth_low": "RTH Low",
    "gap_fill": "Gap Fill",
}

# Display names for VPL (Volume Profile Levels)
VPL_DISPLAY_NAMES = {
    "poc": "Point of Control",
    "vah": "Value Area High",
    "val": "Value Area Low",
}

# Valid timeframes for PRICE alerts
VALID_TIMEFRAMES = {
    "1",
    "5",
    "15",
    "30",
    "60",  # TradingView numeric format (minutes)
    "1m",
    "5m",
    "15m",
    "30m",
    "1h",
    "4h",
    "D",  # Standard format
    "1S",
    "5S",
    "15S",
    "30S",  # TradingView seconds format
    "1s",
    "5s",
    "15s",
    "30s",  # Lowercase seconds
}


def is_context_alert(message: str) -> bool:
    """
    Check if message is a context alert (market data, not a trade alert).

    Trade alerts come from specific indicators designed to generate trade alerts.
    Context alerts provide market data used for trade qualification.

    Returns:
        True if this is a context alert (KDL, VPL, MA, etc.)
        False if this is a trade alert (PWR, FVGREV, BBREV_CROSS, etc.) or unknown
    """
    if "|" not in message:
        return False

    parts = message.split("|")
    alert_type = parts[0].strip().upper()

    if (
        alert_type in TRADE_ALERT_SOURCES
        or alert_type in TTS_ONLY_DISPLAY_SOURCES
        or alert_type in INDICATOR_LEVEL_CROSS_SOURCES
        or alert_type in FORECAST_ADVISORY_SOURCES
        or alert_type in RANGE_BIAS_FLIP_SOURCES
        or alert_type in RANGE_BIAS_ALIGN_SOURCES
        or alert_type in VALUE_AREA_TAG_SOURCES
        or alert_type == "HEARTBEAT"
    ):
        return False

    # Everything else is a context alert (MA, RVW, 2DVW, FVG, KDL, VPL, etc.)
    return True


def parse_context_alert(
    message: str, level_names: Optional[dict[str, str]] = None
) -> Optional[ParsedContextAlertResult]:
    """
    Parse pipe-delimited context alert (market data).

    Context alerts provide market data used for trade alert qualification:
    - Levels: price levels from various sources
    - Zones: FVG zones for demand/supply areas
    - Conditions: market conditions (momentum, volatility, etc.)

    Formats:
    - KDL|MES1!|sett:6050|ph:6075|...     (Key Daily Levels)
    - VPL|MES1!|poc:6045|vah:6060|val:6030 (Volume Profile Levels)
    - MA|MES1!|5m8EMA|6048.75             (Moving Average)
    - RVW|MES1!|rvw_d:6045.25|rvw_d_u1:6060|... (Rolling VWAP, batched CL + +1σ)
    - 2DVW|MES1!|6042.75                  (2-Day VWAP)

    Args:
        message: Raw alert message
        level_names: Optional mapping of short names to full names

    Returns:
        Parsed dict or None if invalid
    """
    if level_names is None:
        level_names = DEFAULT_LEVEL_NAMES

    parts = message.split("|")

    if len(parts) < 2:
        log_warning(f"Skipping invalid context alert format. Message: {message}")
        return None

    alert_type = parts[0].upper()

    # Detect TVID (field 1 if it's a 6-digit number, otherwise '000000')
    tvid, data_parts = _detect_tvid(parts)
    # First element of data_parts is the ticker
    if not data_parts:
        log_warning(f"Skipping invalid context alert format (no ticker). Message: {message}")
        return None
    ticker = normalize_ticker(data_parts[0])
    remaining = data_parts[1:]  # Everything after ticker

    result: Optional[ParsedContextAlertResult] = None

    # Key Daily Levels (batch, key:value format)
    if alert_type == "KDL":
        result = _parse_level_alert("static", ticker, remaining, level_names, source="KDL")
        if result:
            result["source"] = "KDL"

    # Volume Profile Levels — new trailing-JSON feed (composite + session profiles)
    # from volume-profile-hd.pine; falls back to the old batched key:value format
    # (archived volume-profile-levels.pine) during the indicator swap.
    elif alert_type == "VPL":
        _, vpl_blob = _pop_trailing_json(remaining)
        if vpl_blob:
            result = _parse_vpl_json(ticker, vpl_blob)
        else:
            result = _parse_level_alert("static", ticker, remaining, level_names, source="VPL")
        if result:
            result["source"] = "VPL"

    elif alert_type == "FVGNEW":
        result = _parse_fvg_new_alert(ticker, remaining, message)
        if result and tvid != "000000":
            result["tvid"] = tvid

    elif alert_type == "FVGFILL":
        result = _parse_fvg_fill_alert(ticker, remaining, message)
        if result and tvid != "000000":
            result["tvid"] = tvid

    # S/R consolidation zones (SUP = support, RES = resistance)
    elif alert_type in ("SUP", "RES"):
        zone_type = "support" if alert_type == "SUP" else "resistance"
        result = _parse_sr_zone_alert(ticker, remaining, message, zone_type, alert_type)
        if result and tvid != "000000":
            result["tvid"] = tvid

    # S/R zone invalidation (SUPFILL = support filled, RESFILL = resistance filled)
    elif alert_type in ("SUPFILL", "RESFILL"):
        zone_type = "support" if alert_type == "SUPFILL" else "resistance"
        result = _parse_sr_zone_fill_alert(ticker, remaining, message, zone_type, alert_type)
        if result and tvid != "000000":
            result["tvid"] = tvid

    # Moving Averages (single level format)
    elif alert_type == "MA":
        result = _parse_ma_alert(ticker, remaining, message)

    # Rolling VWAP (batch key:value: centerline + +1σ per VWAP; −1σ mirrored below)
    elif alert_type == "RVW":
        result = _parse_level_alert("static", ticker, remaining, level_names, source="RVW")
        if result:
            result["source"] = "RVW"
            _add_vwap_mirror_bands(result["levels"], ticker)

    # 2-Day VWAP (single level format)
    elif alert_type == "2DVW":
        result = _parse_2dvw_alert(ticker, remaining, message)

    # Price update (for trade management)
    elif alert_type == "PRICE":
        result = _parse_price_alert(ticker, remaining, message)

    # Directional overlays for the confluence engine (RSIDIR, TRCDIR)
    elif alert_type in DIRECTIONAL_STATE_SOURCES:
        result = _parse_directional_alert(alert_type, ticker, remaining, message)

    else:
        log_warning(f"Skipping unknown context alert type: {alert_type}. Message: {message}")
        return None

    # Extract source override if present in message
    if result:
        for part in parts:
            if part.startswith("source:"):
                result["source"] = part.split(":")[1]
                break

    return result


# Every other key:value pair on a KDL/VPL payload IS a price, so a string-valued key that
# reaches the float() fall-through below either mints a phantom level (`tf:5` → a level
# named "tf" at 5.0, written to the levels table) or logs a spurious warning. This set is
# the guard; adding a string key to a payload means adding it here.
#
# `event` has no sender today — key-daily-levels.pine's gap_filled webhook was deleted once
# GapFillSubscriber became the sole writer of gaps.filled_at. It stays listed because the
# token is cheap and the failure it prevents is silent.
_STRING_VALUED_KEYS = frozenset({"source", "tf", "gapdir", "event"})


def _parse_level_alert(
    alert_type: str,
    ticker: str,
    data_parts: list[str],
    level_names: dict[str, str],
    source: Optional[str] = None,
) -> ParsedLevelsAlertDict:
    """Parse KDL or VPL level alert (batch key:value format)."""
    levels: dict[str, LevelPriceEntryDict] = {}
    current_price: Optional[float] = None
    gap_metadata: GapMetadataDict = {}
    chart_tf: Optional[str] = None

    for part in data_parts:
        if ":" not in part:
            continue

        key, value = part.split(":", 1)
        key = key.strip().lower()

        # Must precede the float(value) fall-through below. Every other key:value pair IS a
        # price, so an unguarded string key either mints a phantom level (`tf:5` → a level
        # named "tf" at 5.0, written to the levels table) or logs a spurious warning
        # (`event:gap_filled`). `source` is read off the raw parts before this loop.
        if key in _STRING_VALUED_KEYS:
            if key == "tf":
                chart_tf = value.strip()
            elif key == "gapdir":
                gap_metadata["direction"] = value.strip()
            continue

        try:
            price = float(value.strip())
        except ValueError:
            log_warning(f"Invalid price value: {value}")
            continue

        # Map short name to full name
        full_name = level_names.get(key, key)

        if full_name == "current_price" or key == "price":
            current_price = price
        elif key == "gap":
            gap_metadata["distance"] = price
        elif key == "gapfill":
            # Store gap fill as a level
            gap_metadata["fill_price"] = price
            display_name = (
                KDL_DISPLAY_NAMES.get("gap_fill", "Gap Fill") if source == "KDL" else "Gap Fill"
            )
            levels["gap_fill"] = {"price": price, "display_name": display_name}
        else:
            # Get display name based on source
            display_name = None
            if source == "KDL":
                display_name = KDL_DISPLAY_NAMES.get(full_name, full_name.replace("_", " ").title())
            elif source == "VPL":
                display_name = VPL_DISPLAY_NAMES.get(full_name, full_name.upper())
            elif source == "RVW":
                display_name = RVW_DISPLAY_NAMES.get(full_name, full_name.replace("_", " ").upper())

            # Store both price and display_name
            levels[full_name] = {"price": price, "display_name": display_name}

    result: ParsedLevelsAlertDict = {
        "type": "levels",
        "alert_type": alert_type,
        "ticker": ticker,
        "current_price": current_price,
        "levels": levels,
    }

    # Add gap metadata if present
    if gap_metadata:
        result["gap"] = gap_metadata

    if chart_tf:
        result["chart_tf"] = chart_tf

    return result


def _parse_vpl_json(ticker: str, blob: dict[str, object]) -> ParsedLevelsAlertDict:
    """Parse the VPL trailing-JSON level feed from volume-profile-hd.pine.

    Fans the composite + current-session + prior-RTH POC/VAH/VAL into one levels row
    each (c_poc/c_vah/c_val, s_poc/s_vah/s_val, p_poc/p_vah/p_val), plus the composite
    HVN/LVN node arrays into c_hvn1.. / c_lvn1.. (nearest-first). The composite display
    name carries the session count + basis so the CONF alert body can name the context.
    """
    levels: dict[str, LevelPriceEntryDict] = {}

    comp = blob.get("composite")
    # Composite levels read as a natural phrase — "the 20 session globex composite POC"
    # — so the level-cross TTS speaks it cleanly. sessions + basis ride in from the feed.
    comp_prefix = "composite "
    if isinstance(comp, dict):
        bits: list[str] = []
        sessions = comp.get("sessions")
        if isinstance(sessions, (int, float)) and not isinstance(sessions, bool):
            bits.append(f"{int(sessions)} session")
        basis = comp.get("basis")
        if isinstance(basis, str) and basis:
            bits.append(basis)
        if bits:
            comp_prefix = "the " + " ".join(bits) + " composite "

    def _fan(scope: object, prefix: str, name_for: Callable[[str], str]) -> None:
        if not isinstance(scope, dict):
            return
        for key, disp in (("poc", "POC"), ("vah", "VAH"), ("val", "VAL")):
            v = scope.get(key)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                levels[f"{prefix}_{key}"] = {
                    "price": round_price_for_ticker(float(v), ticker),
                    "display_name": name_for(disp),
                }

    def _fan_nodes(scope: object, kind: str, disp: str) -> None:
        if not isinstance(scope, dict):
            return
        arr = scope.get(kind)
        if not isinstance(arr, list):
            return
        for i, v in enumerate(arr, start=1):
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                levels[f"c_{kind}{i}"] = {
                    "price": round_price_for_ticker(float(v), ticker),
                    "display_name": f"{comp_prefix}{disp} {i}",
                }

    _fan(comp, "c", lambda disp: f"{comp_prefix}{disp}")
    _fan(blob.get("session"), "s", lambda disp: f"Session {disp}")
    _fan(blob.get("prior"), "p", lambda disp: f"Prior {disp}")
    _fan_nodes(comp, "hvn", "HVN")
    _fan_nodes(comp, "lvn", "LVN")

    return {
        "type": "levels",
        "alert_type": "static",
        "ticker": ticker,
        "current_price": None,
        "levels": levels,
    }


def _parse_fvg_new_alert(
    ticker: str, parts: list[str], message: str = ""
) -> Optional[ParsedZoneNewAlertDict]:
    """
    Parse FVGNEW (notification that a new FVG zone was confirmed).

    Format: FVGNEW|MES1!|demand|6045|6040
    """
    if len(parts) < 3:
        log_warning(f"Skipping invalid FVGNEW alert: missing parts. Message: {message}")
        return None

    try:
        zone_type = parts[0].lower()  # demand or supply
        top_price = float(parts[1])
        bottom_price = float(parts[2])

        result = ParsedZoneNewAlertDict(
            type="zone_new",
            ticker=ticker,
            zone_type=zone_type,
            top_price=top_price,
            bottom_price=bottom_price,
            source="FVGNEW",
        )
        # parts: [zone_type, top, bottom, htfLabel, chartTfLabel, runStartIso]
        if chart_tf := _opt_tf(parts, 4):
            result["chart_tf"] = chart_tf
        return result
    except (ValueError, IndexError) as e:
        log_warning(f"Skipping invalid FVGNEW alert values: {e}. Message: {message}")
        return None


def _parse_fvg_fill_alert(
    ticker: str, parts: list[str], message: str = ""
) -> Optional[ParsedZoneFillAlertDict]:
    """
    Parse FVGFILL (notification that an FVG zone was filled/mitigated).

    Format: FVGFILL|MES1!|demand|6050|6045
    """
    if len(parts) < 3:
        log_warning(f"Skipping invalid FVGFILL alert: missing parts. Message: {message}")
        return None

    try:
        zone_type = parts[0].lower()  # demand or supply
        top_price = float(parts[1])
        bottom_price = float(parts[2])

        result = ParsedZoneFillAlertDict(
            type="zone_fill",
            ticker=ticker,
            zone_type=zone_type,
            direction=zone_type,
            top_price=top_price,
            bottom_price=bottom_price,
            source="FVGFILL",
        )
        # parts: [zone_type, top, bottom, htfLabel, chartTfLabel, runStartIso]
        if chart_tf := _opt_tf(parts, 4):
            result["chart_tf"] = chart_tf
        return result
    except (ValueError, IndexError) as e:
        log_warning(f"Skipping invalid FVGFILL alert values: {e}. Message: {message}")
        return None


def _parse_sr_zone_alert(
    ticker: str, parts: list[str], message: str, zone_type: str, source: str
) -> Optional[ParsedZoneNewAlertDict]:
    """
    Parse SUP/RES alert (S/R consolidation zone).

    Format: SUP|MES1!|6880.00|6920.00
            RES|MES1!|6950.00|6975.00
    """
    if len(parts) < 2:
        log_warning(f"Skipping invalid {source} alert: missing parts. Message: {message}")
        return None

    try:
        top_price = float(parts[0])
        bottom_price = float(parts[1])

        return ParsedZoneNewAlertDict(
            type="zone_new",
            ticker=ticker,
            zone_type=zone_type,
            top_price=top_price,
            bottom_price=bottom_price,
            source=source,
        )
    except (ValueError, IndexError) as e:
        log_warning(f"Skipping invalid {source} alert values: {e}. Message: {message}")
        return None


def _parse_sr_zone_fill_alert(
    ticker: str, parts: list[str], message: str, zone_type: str, source: str
) -> Optional[ParsedZoneFillAlertDict]:
    """
    Parse SUPFILL/RESFILL (S/R zone invalidated).

    Format: SUPFILL|MES1!|6914.00|6889.00
            RESFILL|MES1!|6924.50|6887.25
    """
    if len(parts) < 2:
        log_warning(f"Skipping invalid {source} alert: missing parts. Message: {message}")
        return None

    try:
        top_price = float(parts[0])
        bottom_price = float(parts[1])

        return ParsedZoneFillAlertDict(
            type="zone_fill",
            ticker=ticker,
            zone_type=zone_type,
            direction=zone_type,
            top_price=top_price,
            bottom_price=bottom_price,
            source=source,
        )
    except (ValueError, IndexError) as e:
        log_warning(f"Skipping invalid {source} alert values: {e}. Message: {message}")
        return None


def _parse_ma_alert(
    ticker: str, parts: list[str], message: str = ""
) -> Optional[ParsedSingleLevelAlertDict]:
    """
    Parse MA (Moving Average) alert.

    Formats supported:
    1. Level update: MA|MES1!|5m8EMA|6048.75
    2. Approach alert: MA|SPX||approaching 8d EMA|6885 (skipped)
    3. Cross alert: MA|MES1!|bearish|Death Cross|6939.25 (skipped - not a level update)
    """
    if len(parts) < 2:
        log_warning(f"Skipping invalid MA alert: missing parts. Message: {message}")
        return None

    # Check if this is an approach alert (format: ||approaching...)
    # parts[0] will be empty string (direction field) for approach alerts
    if parts[0] == "" or (parts[0] and "approaching" in parts[0].lower()):
        # This is an approach alert, not a level update
        # These are approach alerts, not level updates - skip for now
        log_debug(f"Skipping MA approach alert (not a level update): {message}")
        return None

    # Check if this is a cross alert (format: MA|ticker|direction|Cross Name|price)
    # Direction will be "bullish" or "bearish", and parts[1] will be non-numeric (e.g., "Death Cross")
    if parts[0].lower() in ("bullish", "bearish"):
        # This is a MA cross alert (Death Cross, Golden Cross, etc.)
        # Not a level update - skip gracefully
        log_debug(f"Skipping MA cross alert (not a level update): {message}")
        return None

    # Standard level update format
    try:
        ma_name = parts[0]  # e.g., "5m8EMA", "D21EMA"
        price = round_price_for_ticker(float(parts[1]), ticker)
    except (ValueError, IndexError) as e:
        log_warning(f"Skipping invalid MA alert values: {e}. Message: {message}")
        return None

    display_name = MA_DISPLAY_NAMES.get(ma_name, ma_name)

    return ParsedSingleLevelAlertDict(
        type="level",
        level_type="ma",
        ticker=ticker,
        name=ma_name,
        display_name=display_name,
        price=price,
        source="MA",
    )


def _add_vwap_mirror_bands(levels: dict[str, LevelPriceEntryDict], ticker: str) -> None:
    """Reflect each emitted +1σ band across its centerline to synthesize −1σ.

    rolling-vwap.pine sends only the centerline (rvw_d) and the +1σ band
    (rvw_d_u1) per VWAP; the −1σ band is exactly symmetric (2·CL − upper), so
    Keryx mirrors it here rather than doubling the webhook payload.
    """
    for period in ("d", "dalt", "w", "m", "q", "y"):
        cl = levels.get(f"rvw_{period}")
        upper = levels.get(f"rvw_{period}_u1")
        if cl and upper:
            name = f"rvw_{period}_l1"
            levels[name] = {
                "price": round_price_for_ticker(2 * cl["price"] - upper["price"], ticker),
                "display_name": RVW_DISPLAY_NAMES.get(name),
            }


def _parse_2dvw_alert(
    ticker: str, parts: list[str], message: str = ""
) -> Optional[ParsedSingleLevelAlertDict]:
    """
    Parse 2DVW (2-Day VWAP) alert.

    Format: 2DVW|MES1!|6042.75
    """
    if len(parts) < 1:
        log_warning(f"Skipping invalid 2DVW alert: missing parts. Message: {message}")
        return None

    # Check if this is an approach alert (format: ||approaching...)
    if parts[0] == "" or (parts[0] and "approaching" in parts[0].lower()):
        log_debug(f"Skipping 2DVW approach alert (not a level update): {message}")
        return None

    try:
        price = round_price_for_ticker(float(parts[0]), ticker)
    except (ValueError, IndexError) as e:
        log_warning(f"Skipping invalid 2DVW alert values: {e}. Message: {message}")
        return None

    return ParsedSingleLevelAlertDict(
        type="level",
        level_type="vwap",
        ticker=ticker,
        name="2dvw",
        display_name="2-Day VWAP",
        price=price,
        source="2DVW",
    )


def _parse_price_alert(
    ticker: str, parts: list[str], message: str = ""
) -> Optional[ParsedPriceAlertDict]:
    """
    Parse PRICE alert (for trade management).

    Format: PRICE|SPX|1m|6045.25
    """
    if len(parts) < 2:
        log_warning(f"Skipping invalid PRICE alert: missing parts. Message: {message}")
        return None

    try:
        timeframe = parts[0]  # e.g., "1m", "5m", "15m"
        price = float(parts[1])
    except (ValueError, IndexError) as e:
        log_warning(f"Skipping invalid PRICE alert values: {e}. Message: {message}")
        return None

    if timeframe not in VALID_TIMEFRAMES:
        log_warning(f"Invalid PRICE timeframe: {timeframe}")
        # Still parse it, just warn

    return ParsedPriceAlertDict(
        type="price",
        ticker=ticker,
        timeframe=timeframe,
        price=price,
        source="PRICE",
    )


def _parse_directional_alert(
    source: str, ticker: str, parts: list[str], message: str = ""
) -> Optional[ParsedDirectionalAlertDict]:
    """
    Parse a directional-overlay alert (RSIDIR / TRCDIR) for the confluence engine.

    Format: RSIDIR|MES1!|5|bull   (source | ticker | tf | dir)
            TRCDIR|MES1!|5|bear
    dir is bull / bear / none (case-insensitive). Stored in directional_states,
    not the levels table.
    """
    if len(parts) < 2:
        log_warning(f"Skipping invalid {source} alert: missing parts. Message: {message}")
        return None

    timeframe = parts[0].strip() or None
    direction = parts[1].strip().lower()
    if direction not in ("bull", "bear", "none"):
        log_warning(f"Skipping {source} alert: bad direction {direction!r}. Message: {message}")
        return None

    return ParsedDirectionalAlertDict(
        type="directional",
        ticker=ticker,
        source=source,
        direction=direction,
        timeframe=timeframe,
    )


def parse_trade_alert(message: str) -> ParsedTradeAlertDict:
    """
    Parse trade alert from plain text message.

    Supports formats:
    1. Pipe-delimited FVGREV format (zone bounds + age + gated now in trailing JSON):
       "FVGREV|TVID|TICKER|DIR|ENTRY|REASON|EXTREME|CONFIRM_TS|ZONE_TVID|SOURCE_TF|final|CHART_TF|{json}"
       - EXTREME is recovered into metadata (MAE proxy). zone_low/zone_high/
         zone_age_min/gated/gate_reason arrive in the trailing-JSON blob.
    2. Pipe-delimited noteworthy-candles.pine format (NWC):
       "NWC|TVID|TICKER|SUBTYPE|DIR|LABEL|O|H|L|C"

    Args:
        message: Raw alert message

    Returns:
        Parsed trade alert dict
    """
    result: ParsedTradeAlertDict = {
        "type": "trade_alert",
        "message": message,
        "ticker": None,
        "direction": None,
        "pattern_type": None,
        "price": None,
        "timeframe": None,
        "source": None,
    }

    # Check if message is pipe-delimited format
    if "|" in message:
        parts = message.split("|")
        if len(parts) >= 2:
            # First segment is the source indicator acronym
            result["source"] = parts[0].upper()

            # Detect TVID (field 1 if it's a 6-digit number)
            tvid, data_parts = _detect_tvid(parts)
            p = data_parts  # [ticker, ...remaining]

            # Pop the optional trailing-JSON metadata blob (FVGREV/FVGCBO) so the
            # core positional indices below are unaffected; pre-JSON payloads → {}.
            p, trailing_meta = _pop_trailing_json(p)

            # Store alert_tvid as a first-class field
            if tvid != "000000":
                result["alert_tvid"] = tvid

            if p:
                ticker_part = normalize_ticker(p[0])
                if ticker_part:
                    result["ticker"] = ticker_part

            # Parse based on source type
            if result["source"] == "FVGREV" and len(p) >= 6:
                # FVGREV format (after alert-TVID extraction + trailing-JSON pop):
                #   p[0]=TICKER, p[1]=DIR, p[2]=ENTRY, p[3]=REASON, p[4]=EXTREME,
                #   p[5]=CONFIRM_TIME, p[6]=ZONE_TVID (optional),
                #   p[7]=SOURCE_TF (optional), p[8]=phase ("final"),
                #   p[9]=CHART_TF (optional).
                #   zone_low / zone_high / zone_age_min / gated / gate_reason now live
                #   in the trailing JSON (self-describing; flow through trailing_meta).
                result["direction"] = p[1].lower()
                result["pattern_type"] = p[3]
                try:
                    result["price"] = float(p[2])
                except (ValueError, TypeError):
                    pass
                try:
                    fvg_meta: TradeAlertMetadataDict = {
                        "confirm_time": p[5],
                    }
                    # Recover p[4]=EXTREME (zone penetration / MAE proxy).
                    try:
                        fvg_meta["extreme"] = float(p[4])
                    except (ValueError, TypeError):
                        pass
                    if tvid != "000000":
                        fvg_meta["tvid"] = tvid
                    if source_tf := _opt_tf(p, 7):
                        fvg_meta["source_tf"] = source_tf
                    if chart_tf := _opt_tf(p, 9):
                        fvg_meta["chart_tf"] = chart_tf
                    # Trailing-JSON enrichment: zone_low/zone_high/zone_age_min/gated/
                    # gate_reason + gate inputs (nearest_opp_*, slope_deg, …). Self-
                    # describing, so new keys flow through without parser churn.
                    fvg_meta.update(cast(TradeAlertMetadataDict, trailing_meta))
                    result["metadata"] = fvg_meta
                except (ValueError, TypeError):
                    log_warning(f"FVGREV parse error: could not parse zone data from {parts}")
                if len(p) > 6 and _TVID_RE.match(p[6].strip()):
                    result["zone_tvid"] = p[6].strip()
                return result

            elif result["source"] == "FVGCBO" and len(p) >= 5:
                # FVGCBO (compression-breakout continuation) — peer of FVGREV.
                # After alert-TVID extraction + trailing-JSON pop:
                #   p[0]=TICKER, p[1]=DIR, p[2]=ENTRY, p[3]=ZONE_TVID,
                #   p[4]=CONFIRM_TIME, p[5]=SOURCE_TF (optional),
                #   p[6]=CHART_TF (optional).
                #   zone_low/zone_high + compression/breakout gate inputs are in the
                #   trailing JSON (see fvg.pine f_cbo_json). Fired at the b0-close bar.
                result["direction"] = p[1].lower()
                result["pattern_type"] = "compression_breakout"
                try:
                    result["price"] = float(p[2])
                except (ValueError, TypeError):
                    pass
                try:
                    cbo_meta: TradeAlertMetadataDict = {
                        "confirm_time": p[4],
                    }
                    if tvid != "000000":
                        cbo_meta["tvid"] = tvid
                    if source_tf := _opt_tf(p, 5):
                        cbo_meta["source_tf"] = source_tf
                    if chart_tf := _opt_tf(p, 6):
                        cbo_meta["chart_tf"] = chart_tf
                    cbo_meta.update(cast(TradeAlertMetadataDict, trailing_meta))
                    result["metadata"] = cbo_meta
                except (ValueError, TypeError):
                    log_warning(f"FVGCBO parse error: could not parse payload from {parts}")
                if _TVID_RE.match(p[3].strip()):
                    result["zone_tvid"] = p[3].strip()
                return result

            elif result["source"] == "HEARTBEAT" and len(p) >= 2:
                # HEARTBEAT format (after TVID extraction):
                #   p[0]=TICKER, p[1]=INDICATOR_NAME (stable per-script id,
                #   e.g. "PB_NOTEWORTHY_CANDLES"), p[2]=CHART_TF (optional, added
                #   in PBUtilsLib v49 — older v48 emitters omit it).
                # Used by the alerts-health widget to detect TV alerts
                # that have been paused/expired. No direction or price —
                # heartbeats are pure liveness pings.
                result["pattern_type"] = "heartbeat"
                if len(p) > 1:
                    hb_meta: TradeAlertMetadataDict = {"indicator_name": p[1].strip()}
                    if len(p) > 2 and p[2].strip():
                        hb_meta["chart_tf"] = p[2].strip()
                    result["metadata"] = hb_meta
                return result

            elif result["source"] == "VMVTREG" and len(p) >= 3:
                # VMVTREG format (after TVID extraction):
                #   p[0]=TICKER, p[1]=DIR, p[2]=CLOSE_PRICE
                # Informational — ADX regime change (gray dot transitions to
                # green/red). Retired 2026-06-13 (TRC replaced it), still parsed.
                result["direction"] = p[1].lower()
                try:
                    result["price"] = float(p[2])
                except (ValueError, TypeError):
                    pass
                return result

            elif result["source"] == "ADZX" and len(p) >= 4:
                # ADZX format (after TVID extraction):
                #   p[0]=TICKER, p[1]=DIR (bullish/bearish), p[2]=PRICE (chart
                #   close), p[3]=LINE ("weighted"/"unweighted"/"both"),
                #   p[4]=WEIGHTED_AD, p[5]=UNWEIGHTED_AD, p[6]=CHART_TF.
                # PB Weighted AD zero-line cross — informational only. On a
                # composite ("both"), DIR is the weighted (histogram) line's
                # cross direction; the two AD values carry the divergence read.
                result["direction"] = p[1].lower()
                try:
                    result["price"] = float(p[2])
                except (ValueError, TypeError):
                    pass
                adzx_meta: TradeAlertMetadataDict = {"line": p[3]}
                try:
                    adzx_meta["weighted_ad"] = float(p[4])
                    adzx_meta["unweighted_ad"] = float(p[5])
                except (ValueError, IndexError):
                    pass
                if chart_tf := _opt_tf(p, 6):
                    adzx_meta["chart_tf"] = chart_tf
                result["metadata"] = adzx_meta
                return result

            elif result["source"] == "LRCTAG" and _is_confirmed_reversal(p):
                # Confirmed reversal (linear-regression-channel.pine EMA-2/2):
                #   p[3]="rev", p[8]=SLOPE_DIR, p[9]=SIDE. Trade-opening payload.
                return _parse_confirmed_reversal(result, p, tvid, "LRCTAG")

            elif result["source"] == "LRCTAG" and len(p) >= 12:
                # LRCTAG format (after TVID extraction):
                #   p[0]=TICKER, p[1]=DIR (bullish/bearish), p[2]=TRIGGER_PRICE,
                #   p[3]=SIDE (upper/lower), p[4]=TRIGGER_MULT (sigma),
                #   p[5]=TF (e.g. "60"), p[6]=CLOSE, p[7]=SLOPE_DIR (bull/bear/flat),
                #   p[8]=TREND_STRENGTH, p[9]=MIDLINE, p[10]=DEV,
                #   p[11]=CHAN_TOP, p[12]=CHAN_BOT.
                # Informational — fires when price tags the with/against-trend σ
                # band on a rolling linreg channel (linear-regression-channel.pine).
                # Routed via TradeAlertService for Alerts-page visibility, but
                # short-circuited to TTS_ONLY in the qualifier (never opens a trade).
                result["direction"] = p[1].lower()
                try:
                    result["price"] = float(p[2])
                except (ValueError, TypeError):
                    pass
                try:
                    lrc_meta: TradeAlertMetadataDict = {
                        "side": p[3],
                        "trigger_mult": float(p[4]),
                        "chart_tf": p[5],
                        "close_price": float(p[6]),
                        "slope_dir": p[7],
                        "trend_strength": float(p[8]),
                        "midline": float(p[9]),
                        "dev": float(p[10]),
                        "chan_top": float(p[11]),
                        "chan_bottom": float(p[12]),
                    }
                    if tvid != "000000":
                        lrc_meta["tvid"] = tvid
                    result["metadata"] = lrc_meta
                except (ValueError, TypeError):
                    log_warning(f"LRCTAG parse error: could not parse payload from {parts}")
                return result

            elif result["source"] == "HTFPVTSWP" and _is_confirmed_reversal(p):
                # Confirmed reversal (pivot-reversal.pine EMA-2/2):
                #   p[3]="rev", p[8]=SWEPT_PRICE. Trade-opening payload.
                return _parse_confirmed_reversal(result, p, tvid, "HTFPVTSWP")

            elif result["source"] == "HTFPVTSWP" and len(p) >= 4:
                # HTFPVTSWP format (after TVID extraction):
                #   p[0]=TICKER, p[1]=DIR (bullish/bearish), p[2]=SWEPT_PRICE,
                #   p[3]=TF (HTF label, e.g. "1H").
                # Informational — fires when chart price breaches an HTF pivot
                # (External Range Liquidity sweep). Bull = HTF pivot LOW taken;
                # bear = HTF pivot HIGH taken. From pivot-tracker.pine.
                result["direction"] = p[1].lower()
                try:
                    result["price"] = float(p[2])
                except (ValueError, TypeError):
                    pass
                htfpvt_meta: TradeAlertMetadataDict = {"chart_tf": p[3]}
                result["metadata"] = htfpvt_meta
                return result

            elif result["source"] == "NWC" and len(p) >= 8:
                # NWC ("noteworthy candle") payload (after TVID extraction):
                #   p[0]=TICKER, p[1]=SUBTYPE, p[2]=DIR, p[3]=LABEL,
                #   p[4]=O, p[5]=H, p[6]=L, p[7]=C, p[8]=TF, p[9]="p1" (push, optional)
                # TF = detecting timeframe ("5"/"15"/…); the indicator stamps "p1" only
                # for TFs at/above its push threshold (≥15m) so Keryx pushes without a
                # per-source TF rule. TF/p1 are trailing + optional (tolerates the
                # indicator rollout landing before or after this parser).
                # Single generic heads-up source from noteworthy-candles.pine. The
                # formation type lives in SUBTYPE (machine code, e.g. "engulf")
                # + LABEL (spoken phrase, e.g. "engulfing"); adding a new
                # formation is an indicator-only change. Informational — routed
                # via TradeAlertService for Alerts-page visibility but short-
                # circuited to TTS_ONLY in the qualifier (never opens a trade).
                # Price = alert-bar close.
                result["direction"] = p[2].lower()
                result["pattern_type"] = p[1]
                try:
                    alert_candle_open = float(p[4])
                    alert_candle_high = float(p[5])
                    alert_candle_low = float(p[6])
                    alert_candle_close = float(p[7])
                    result["price"] = alert_candle_close
                    nwc_meta: TradeAlertMetadataDict = {
                        "subtype": p[1],
                        "label": p[3],
                        "alert_candle_open": alert_candle_open,
                        "alert_candle_high": alert_candle_high,
                        "alert_candle_low": alert_candle_low,
                        "alert_candle_close": alert_candle_close,
                    }
                    if len(p) > 8 and p[8]:
                        nwc_meta["tf"] = p[8]
                    if len(p) > 9 and p[9].strip().lower() == "p1":
                        nwc_meta["push"] = True
                    if tvid != "000000":
                        nwc_meta["tvid"] = tvid
                    result["metadata"] = nwc_meta
                except (ValueError, TypeError):
                    log_warning(f"NWC parse error: could not parse payload from {parts}")
                return result  # Fully parsed

            elif result["source"] == "WYCKSWP" and len(p) >= 7:
                # WYCKSWP payload (after TVID extraction + trailing-JSON pop):
                #   p[0]=TICKER, p[1]=DIR (long/short), p[2]=LABEL (spoken phrase),
                #   p[3]=O, p[4]=H, p[5]=L, p[6]=C
                #   trailing JSON: level, subtype (spring/upthrust/terminal/st),
                #   tf ("5"/"15"/"30"/"60"/"240" — drives push priority), …
                # wyckoff-spring-upthrust.pine spring/upthrust reversals. COMPANION
                # notification source: NOT in TRADE_ALERT_SOURCES, so it never
                # publishes TradeAlertStoredEvent / reaches the qualifier — handled
                # by the dedicated TTS-only branch in handle_trade_alert. DIR is
                # long/short on the wire; stored as bullish/bearish so the
                # Alerts-page direction tint matches the other sources.
                wyck_dir = p[1].lower()
                result["direction"] = "bullish" if wyck_dir == "long" else "bearish"
                result["pattern_type"] = str(trailing_meta.get("subtype") or "")
                try:
                    result["price"] = float(p[6])
                    wyck_meta: TradeAlertMetadataDict = {
                        "side": wyck_dir,
                        "label": p[2],
                        "subtype": str(trailing_meta.get("subtype") or ""),
                        "tf": str(trailing_meta.get("tf") or ""),
                        "alert_candle_open": float(p[3]),
                        "alert_candle_high": float(p[4]),
                        "alert_candle_low": float(p[5]),
                        "alert_candle_close": float(p[6]),
                    }
                    lvl = trailing_meta.get("level")
                    if isinstance(lvl, (int, float)):
                        wyck_meta["level"] = float(lvl)
                    if trailing_meta.get("terminal"):
                        wyck_meta["terminal"] = True
                    if trailing_meta.get("push"):
                        # Indicator stamps push=true only for TFs at/above its push
                        # threshold (≥1H) so Keryx pushes without a per-source TF rule.
                        wyck_meta["push"] = True
                    if tvid != "000000":
                        wyck_meta["tvid"] = tvid
                    result["metadata"] = wyck_meta
                except (ValueError, TypeError):
                    log_warning(f"WYCKSWP parse error: could not parse payload from {parts}")
                return result  # Fully parsed

            elif result["source"] == "QM" and len(p) >= 7:
                # QM payload (after TVID extraction + trailing-JSON pop):
                #   p[0]=TICKER, p[1]=DIR (long/short), p[2]=LABEL (spoken phrase),
                #   p[3]=O, p[4]=H, p[5]=L, p[6]=C
                #   trailing JSON: level (left-shoulder QM level), subtype (qm/deep),
                #   trigger (break/retrace), tf ("5"/"15"/"30"/"60"/"240" — drives
                #   push priority), head/base/head_ext_pts/retrace_bars (analysis), …
                # quasimodo.pine over-and-under reversals. COMPANION notification
                # source: NOT in TRADE_ALERT_SOURCES, so it never publishes
                # TradeAlertStoredEvent / reaches the qualifier — handled by the
                # dedicated TTS-only branch in handle_trade_alert. DIR is long/short
                # on the wire; stored as bullish/bearish so the Alerts-page direction
                # tint matches the other sources.
                qm_dir = p[1].lower()
                result["direction"] = "bullish" if qm_dir == "long" else "bearish"
                result["pattern_type"] = str(trailing_meta.get("subtype") or "")
                try:
                    result["price"] = float(p[6])
                    qm_meta: TradeAlertMetadataDict = {
                        "side": qm_dir,
                        "label": p[2],
                        "subtype": str(trailing_meta.get("subtype") or ""),
                        "trigger": str(trailing_meta.get("trigger") or ""),
                        "tf": str(trailing_meta.get("tf") or ""),
                        "alert_candle_open": float(p[3]),
                        "alert_candle_high": float(p[4]),
                        "alert_candle_low": float(p[5]),
                        "alert_candle_close": float(p[6]),
                    }
                    lvl = trailing_meta.get("level")
                    if isinstance(lvl, (int, float)):
                        qm_meta["level"] = float(lvl)
                    if tvid != "000000":
                        qm_meta["tvid"] = tvid
                    result["metadata"] = qm_meta
                except (ValueError, TypeError):
                    log_warning(f"QM parse error: could not parse payload from {parts}")
                return result  # Fully parsed

            elif result["source"] in ("3HL", "3LH", "HREV") and len(p) >= 5:
                # 3HL / 3LH / HREV payload (after TVID extraction; no trailing JSON):
                #   p[0]=TICKER, p[1]=DIR (bullish/bearish),
                #   p[2]=LABEL (spoken phrase — "3 higher lows"; or for HREV the
                #        stage phrase "possible H pattern forming" / "H pattern confirmed"),
                #   p[3]=PRICE (confirming close — no OHLC candle),
                #   p[4]=TF ("5"/"15"/"30"/"60" — drives push), p[5]="P1" (push, optional).
                # pivot-tracker.pine companion heads-ups; the SOURCE token IS the
                # pattern (3HL = higher-lows base, 3LH = lower-highs base, HREV = the
                # "h"-pattern reversal — no SUBTYPE field). COMPANION notification
                # sources: NOT in TRADE_ALERT_SOURCES, so they never publish
                # TradeAlertStoredEvent / reach the qualifier — handled by the dedicated
                # TTS-only branch in handle_trade_alert. 3HL/3LH stamp "P1" only for TFs
                # ≥15m; HREV stamps "P1" on every fire (both possible + confirmed).
                result["direction"] = p[1].lower()
                result["pattern_type"] = result["source"]
                try:
                    result["price"] = float(p[3])
                    pivot_run_meta: TradeAlertMetadataDict = {
                        "label": p[2],
                        "tf": p[4],
                    }
                    if len(p) > 5 and p[5].strip().lower() == "p1":
                        pivot_run_meta["push"] = True
                    if tvid != "000000":
                        pivot_run_meta["tvid"] = tvid
                    result["metadata"] = pivot_run_meta
                except (ValueError, TypeError):
                    log_warning(
                        f"{result['source']} parse error: could not parse payload from {parts}"
                    )
                return result  # Fully parsed

            elif result["source"] in INDICATOR_LEVEL_CROSS_SOURCES and len(p) >= 4:
                # EMAX5 (5m 8/21 EMA golden/death cross) / E21TAG (5m 21-EMA touch-and-go
                # tag) — moving-averages.pine "Level Crosses" notification webhooks
                # (no TVID, no trailing JSON):
                #   p[0]=TICKER, p[1]=DIR (bullish/bearish),
                #   p[2]=LABEL (full spoken phrase — "5m golden cross" /
                #        "bullish 5m 21 EMA tag"), p[3]=PRICE.
                # Advisory: NOT in TRADE_ALERT_SOURCES; ephemeral (never stored) —
                # _handle_indicator_level_cross fires TTS/push on the source's
                # level_cross.* event and returns.
                result["direction"] = p[1].lower()
                result["pattern_type"] = result["source"]
                try:
                    result["price"] = float(p[3])
                    result["metadata"] = {"label": p[2]}
                except (ValueError, TypeError):
                    log_warning(
                        f"{result['source']} parse error: could not parse payload from {parts}"
                    )
                return result  # Fully parsed

            elif result["source"] in FORECAST_ADVISORY_SOURCES and len(p) >= 4:
                # Ephemeral advisory forecast (IBFX from key-daily-levels.pine, VWBR from
                # rolling-vwap.pine) — identical wire shape. The 10-digit yyMMddHHmm tvid is
                # stripped by _detect_tvid, leaving:
                #   p[0]=TICKER, p[1]=DIR (up/down/flat/short/long), p[2]=LABEL (full spoken
                #   phrase, e.g. "upper VWAP band reclaimed …, fade short, target 6118 …"),
                #   p[3]=PRICE (the forecast target). Advisory: NOT in TRADE_ALERT_SOURCES;
                # ephemeral (never stored) — the forecast-advisory handler speaks the LABEL
                # and fires TTS/push on the source's event (via event_for_source), then returns.
                result["direction"] = p[1].lower()
                result["pattern_type"] = result["source"]
                try:
                    result["price"] = float(p[3])
                    result["metadata"] = {"label": p[2]}
                except (ValueError, TypeError):
                    log_warning(
                        f"{result['source']} parse error: could not parse payload from {parts}"
                    )
                return result  # Fully parsed

            elif result["source"] in RANGE_BIAS_FLIP_SOURCES and len(p) >= 4:
                # RBFLIP (sticky-range bias flip) from range-bias.pine — one alert per flip
                # on a fixed TF set. No TVID, no trailing JSON:
                #   p[0]=TICKER, p[1]=DIR (up/down), p[2]=TF (minute number:
                #   1/3/5/15/60/120/240), p[3]=PRICE (the flip close), p[4]=ALIGNHTF
                #   (optional: the paired HTF range this flip aligned INTO — 30/60/240 —
                #   present only when the same flip also fired an RBALIGN this bar).
                # Advisory: NOT in TRADE_ALERT_SOURCES; ephemeral (never stored) —
                # _handle_range_bias_flip gates TTS/push on the TF's
                # trade_alerts.range_bias_flip_<tf>m event, and suppresses the flip when the
                # aligned-entry notification (align_htf) will be delivered, then returns.
                result["direction"] = p[1].lower()
                result["pattern_type"] = result["source"]
                try:
                    result["price"] = float(p[3])
                    rbflip_meta: TradeAlertMetadataDict = {"tf": p[2].strip()}
                    if len(p) >= 5 and p[4].strip():
                        rbflip_meta["align_htf"] = p[4].strip()
                    result["metadata"] = rbflip_meta
                except (ValueError, TypeError):
                    log_warning(
                        f"{result['source']} parse error: could not parse payload from {parts}"
                    )
                return result  # Fully parsed

            elif result["source"] in RANGE_BIAS_ALIGN_SOURCES and len(p) >= 5:
                # RBALIGN (aligned entry-TF flip) from range-bias.pine — one alert when the entry
                # TF flips into an HTF range's direction. No TVID, no trailing JSON, NO price:
                #   p[0]=TICKER, p[1]=DIR (up/down), p[2]=HTF (range TF: 240/120/60/30),
                #   p[3]=ENTRYTF (flip TF: 15/10/5/3), p[4]=DEPTH (int % into range).
                # Advisory: NOT in TRADE_ALERT_SOURCES; ephemeral (never stored) —
                # _handle_range_bias_align gates TTS/push on the HTF's
                # trade_alerts.range_bias_align_<htf>m event, then returns. ENTRYTF/DEPTH ride
                # in metadata for the spoken phrase only.
                result["direction"] = p[1].lower()
                result["pattern_type"] = result["source"]
                result["metadata"] = {
                    "htf": p[2].strip(),
                    "entry_tf": p[3].strip(),
                    "depth": p[4].strip(),
                }
                return result  # Fully parsed

            elif result["source"] in VALUE_AREA_TAG_SOURCES and len(p) >= 3:
                # PDVATAG / ONVATAG (value-area edge tag) from volume-profile-hd.pine — one alert
                # per session when price first tags a prior value-area high/low. No TVID:
                #   p[0]=TICKER, p[1]=SIDE (vah/val), p[2]=PRICE (the tagged level).
                # Advisory: NOT in TRADE_ALERT_SOURCES; ephemeral (never stored) —
                # _handle_value_area_tag gates TTS/push on trade_alerts.<source> (via
                # event_for_source); SIDE rides in metadata for the spoken phrase.
                result["pattern_type"] = result["source"]
                result["metadata"] = {"side": p[1].strip().lower()}
                try:
                    result["price"] = float(p[2])
                except (ValueError, TypeError):
                    log_warning(
                        f"{result['source']} parse error: could not parse payload from {parts}"
                    )
                return result  # Fully parsed

            elif result["source"] == "TRC" and len(p) >= 3:
                # TRC ("trend regime change") payload (after TVID extraction):
                #   p[0]=TICKER, p[1]=DIR (bullish/bearish), p[2]=PRICE,
                #   p[3]=TRIGGER ("initial"=regime flip | "re-entry"=emergence
                #   re-entry; absent on pre-trigger payloads → "initial").
                # Informational — routed via TradeAlertService for Alerts-page
                # visibility + TTS/push, but short-circuited to TTS_ONLY in the
                # qualifier (never opens a trade). Price = confirmation-bar close.
                result["direction"] = p[1].lower()
                result["pattern_type"] = "trend_regime_change"
                try:
                    result["price"] = float(p[2])
                    trc_meta: TradeAlertMetadataDict = {
                        "trigger": p[3].lower() if len(p) >= 4 else "initial"
                    }
                    if tvid != "000000":
                        trc_meta["tvid"] = tvid
                    result["metadata"] = trc_meta
                except (ValueError, TypeError):
                    log_warning(f"TRC parse error: could not parse payload from {parts}")
                return result  # Fully parsed

            # Fallback for other pipe-delimited formats
            if len(p) > 1:
                remaining_message = " ".join(p[1:])
                message = remaining_message

    # Extract ticker (e.g., MES1!, MES, SPX) if not already extracted
    if not result["ticker"]:
        ticker_match = re.search(r"\b([A-Z]{2,4}\d?!?)\b", message)
        if ticker_match:
            result["ticker"] = normalize_ticker(ticker_match.group(1))

    # Extract direction
    msg_lower = message.lower()
    if "bullish" in msg_lower or "bull" in msg_lower:
        result["direction"] = "bullish"
    elif "bearish" in msg_lower or "bear" in msg_lower:
        result["direction"] = "bearish"
    elif "crossed above" in msg_lower or "broke above" in msg_lower:
        result["direction"] = "bullish"
    elif "crossed below" in msg_lower or "broke below" in msg_lower:
        result["direction"] = "bearish"

    # Extract pattern type (e.g., pin_bar, engulfing, level_break)
    pattern_types = [
        (r"pin\s*bar", "pin_bar"),
        (r"engulfing", "engulfing"),
        (r"doji", "doji"),
        (r"hammer", "hammer"),
        (r"shooting\s*star", "shooting_star"),
        (r"reversal", "reversal"),
        (r"inside\s*bar", "inside_bar"),
        (r"outside\s*bar", "outside_bar"),
        (r"approaching", "level_approach"),
        (r"bounced", "level_bounce"),
        (r"broke\s*(above|below)", "level_break"),
        (r"crossed\s*(above|below)", "level_cross"),
        (r"reclaimed", "level_reclaim"),
        (r"golden\s*cross", "golden_cross"),
        (r"death\s*cross", "death_cross"),
    ]

    for pattern, pattern_type in pattern_types:
        if re.search(pattern, msg_lower):
            result["pattern_type"] = pattern_type
            break

    # Extract price
    price_patterns = [
        r"at\s+(\d+\.?\d*)",
        r"@\s*(\d+\.?\d*)",
        r"price[:\s]+(\d+\.?\d*)",
    ]
    for pattern in price_patterns:
        price_match = re.search(pattern, message)
        if price_match:
            result["price"] = float(price_match.group(1))
            break

    # Fallback: find standalone 4+ digit numbers (common for SPX/futures prices)
    if result["price"] is None:
        numbers = re.findall(r"\b(\d{4,}\.?\d*)\b", message)
        for num in numbers:
            price = float(num)
            if 1000 <= price <= 99999:
                result["price"] = price
                break

    # Extract timeframe
    tf_match = re.search(r"\b(\d+)\s*(m|min|minute|h|hour|d|day|w|week)\b", msg_lower)
    if tf_match:
        result["timeframe"] = f"{tf_match.group(1)}{tf_match.group(2)[0]}"

    # No content-based source fallback. A message reaches this point without a source
    # ONLY when it's plain-text (non-pipe) — i.e. a manual TV alert (a rolling-vwap
    # "approaching" heads-up, a hand-set price alert). Those MUST keep source=None so
    # handle_trade_alert routes them to the manual-alert TTS path (the `elif not source`
    # branch). The old "pattern_type level_* → KDL" guess stamped a source on them, which
    # shunted them to the silent proximity store with no TTS. Real KDL/level alerts are
    # pipe-delimited and already get their source from parts[0] above.

    return result


def extract_price_from_message(message: str) -> Optional[float]:
    """
    Extract price from any message format.

    Looks for patterns like:
    - "at 6045"
    - "@ 6045.25"
    - "price: 6045"
    - Just a number like "6045"
    """
    # Try specific patterns first
    patterns = [
        r"at\s+(\d+\.?\d*)",
        r"@\s*(\d+\.?\d*)",
        r"price[:\s]+(\d+\.?\d*)",
        r":(\d{4,}\.?\d*)",  # After colon, 4+ digit number
    ]

    for pattern in patterns:
        match = re.search(pattern, message, re.IGNORECASE)
        if match:
            return float(match.group(1))

    # Fallback: find any 4+ digit number that looks like a price
    numbers = re.findall(r"\b(\d{4,}\.?\d*)\b", message)
    if numbers:
        # Return the first reasonable price (between 1000 and 99999)
        for num in numbers:
            price = float(num)
            if 1000 <= price <= 99999:
                return price

    return None
