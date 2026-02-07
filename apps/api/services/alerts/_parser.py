"""
Alert Parser - Private module for parsing TradingView alerts

Parses incoming TradingView webhook alerts:
- Context alerts (pipe-delimited): KDL|..., MPL|..., MA|..., etc.
- Trade alerts (pipe-delimited): REV|..., MAC|..., etc.

Alert Categories:
- TRADE: REV, REVM, MAC, ORB, FVGREV (actionable, may trigger trades)
- CONTEXT: KDL, MPL, MA, RVW, DVW, FVG, COND, CAG, PRICE (market data)
- PROXIMITY: Unknown sources (informational, stored in level_alerts)

Context Alert Prefixes:
- KDL: Key Daily Levels (prior day OHLC, overnight H/L, etc.)
- MPL: Market Profile Levels (VAH, VAL, POC, etc.)
- FVG: Fair Value Gaps (bull/bear zones)
- MA:  Moving Averages (EMAs, SMAs at various timeframes)
- RVW: Rolling VWAP (daily, weekly, monthly, quarterly, yearly)
- DVW: Daily VWAP (1-3 day anchored VWAPs)
"""

import re
from typing import Optional

from domain.types import (
    GapMetadataDict,
    LevelPriceEntryDict,
    ParsedConditionsAlertDict,
    ParsedContextAlertResult,
    ParsedLevelsAlertDict,
    ParsedPriceAlertDict,
    ParsedSingleLevelAlertDict,
    ParsedTradeAlertDict,
    ParsedZoneAlertDict,
    ParsedZoneFillAlertDict,
    ParsedZoneItemDict,
    ParsedZonesAlertDict,
)
from utils.logger import log_debug, log_info, log_warning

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
    "D8EMA": "Daily 8 EMA",
    "D21EMA": "Daily 21 EMA",
    "D50EMA": "Daily 50 EMA",
    "D200EMA": "Daily 200 EMA",
}

# Display names for RVW (Rolling VWAP) levels
RVW_DISPLAY_NAMES = {
    "D": "Daily VWAP",
    "DAlt": "Daily Alt VWAP",
    "D+1": "Daily VWAP +1σ",
    "D+2": "Daily VWAP +2σ",
    "D+3": "Daily VWAP +3σ",
    "D-1": "Daily VWAP -1σ",
    "D-2": "Daily VWAP -2σ",
    "D-3": "Daily VWAP -3σ",
    "W": "Weekly VWAP",
    "M": "Monthly VWAP",
    "Q": "Quarterly VWAP",
    "Y": "Yearly VWAP",
}

# Display names for DVW (Daily VWAP 1-3 day) levels
DVW_DISPLAY_NAMES = {
    "1D": "1-Day VWAP",
    "2D": "2-Day VWAP",
    "3D": "3-Day VWAP",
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

# Display names for MPL (Market Profile Levels)
MPL_DISPLAY_NAMES = {
    "poc": "POC",
    "vah": "VAH",
    "val": "VAL",
    "vpoc1": "VPOC 1",
    "vpoc2": "VPOC 2",
    "vpoc3": "VPOC 3",
    "vpoc4": "VPOC 4",
    "top_sp1": "Top SP 1",
    "top_sp2": "Top SP 2",
    "top_sp3": "Top SP 3",
    "bottom_sp1": "Bottom SP 1",
    "bottom_sp2": "Bottom SP 2",
    "bottom_sp3": "Bottom SP 3",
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

    Trade alerts come from specific indicators designed to generate trade signals.
    Context alerts provide market data used for trade qualification.

    Returns:
        True if this is a context alert (KDL, MPL, MA, etc.)
        False if this is a trade alert (REV, REVM, MAC, etc.) or unknown
    """
    if "|" not in message:
        return False

    parts = message.split("|")
    alert_type = parts[0].strip().upper()

    # Whitelist of indicators that generate trade alerts
    # All other indicators generate context alerts
    trade_alert_sources = {
        "REV",  # Reversal signals from indicator
        "REVM",  # Manual reversal signals from UI
        "MAC",  # MA Cross signals (golden/death crosses)
        "ORB",  # Opening Range Breakout signals
        "FVGREV",  # FVG Reversal signals (demand/supply zone reversals)
        "HLS",  # Prior RTH High/Low Scalp (internal level touch alerts)
    }

    # If from a trade alert source, this is NOT a context alert
    if alert_type in trade_alert_sources:
        return False

    # Everything else is a context alert (MA, RVW, DVW, FVG, KDL, MPL, etc.)
    return True


# Backwards compatibility alias (will be removed in future)
is_level_alert = is_context_alert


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
    - MPL|MES1!|poc:6045|vah:6060|...     (Market Profile Levels)
    - FVG|MES1!|bull|6050|6045            (Fair Value Gap)
    - MA|MES1!|5m8EMA|6048.75             (Moving Average)
    - RVW|MES1!|D|6045.25                 (Rolling VWAP)
    - DVW|MES1!|2D|6042.75                (Daily VWAP)
    - COND|SPX|Fade Longs|8.5|PRIME|...  (Conditions/Reversal Setup)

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
    # Normalize ticker: strip trailing ! (TradingView continuous contract format)
    ticker = parts[1].rstrip("!")

    result: Optional[ParsedContextAlertResult] = None

    # Key Daily Levels (batch, key:value format)
    if alert_type == "KDL":
        result = _parse_level_alert("static", ticker, parts[2:], level_names, source="KDL")
        if result:
            result["source"] = "KDL"

    # Market Profile Levels (batch, key:value format)
    elif alert_type == "MPL":
        result = _parse_level_alert("static", ticker, parts[2:], level_names, source="MPL")
        if result:
            result["source"] = "MPL"

    # Fair Value Gaps (zone format)
    elif alert_type == "FVG":
        result = _parse_fvg_alert(ticker, parts[2:], message)

    elif alert_type == "FVGACTIVE":
        result = _parse_fvg_active_alert(ticker, parts[2:])

    elif alert_type == "FVGFILL":
        result = _parse_fvg_fill_alert(ticker, parts[2:], message)

    # Moving Averages (single level format)
    elif alert_type == "MA":
        result = _parse_ma_alert(ticker, parts[2:], message)

    # Rolling VWAP (single level format)
    elif alert_type == "RVW":
        result = _parse_rvw_alert(ticker, parts[2:], message)

    # Daily VWAP (single level format)
    elif alert_type == "DVW":
        result = _parse_dvw_alert(ticker, parts[2:], message)

    # Price update (for trade management)
    elif alert_type == "PRICE":
        result = _parse_price_alert(ticker, parts[2:], message)

    # Conditions (reversal setup conditions)
    elif alert_type == "COND":
        result = _parse_conditions_alert(ticker, parts[2:], message)

    # Close and Gaps (daily close price and gap data)
    elif alert_type == "CAG":
        result = _parse_level_alert("static", ticker, parts[2:], level_names, source="CAG")
        if result:
            result["source"] = "CAG"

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


# Backwards compatibility alias (will be removed in future)
parse_level_alert = parse_context_alert


def _parse_level_alert(
    alert_type: str,
    ticker: str,
    data_parts: list[str],
    level_names: dict[str, str],
    source: Optional[str] = None,
) -> ParsedLevelsAlertDict:
    """Parse KDL or MPL level alert (batch key:value format)."""
    levels: dict[str, LevelPriceEntryDict] = {}
    current_price: Optional[float] = None
    gap_metadata: GapMetadataDict = {}

    for part in data_parts:
        if ":" not in part:
            continue

        key, value = part.split(":", 1)
        key = key.strip().lower()

        if key == "source":
            continue

        # Handle gap direction (string value, not a price)
        if key == "gapdir":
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
            if source in ("KDL", "CAG"):
                display_name = KDL_DISPLAY_NAMES.get(full_name, full_name.replace("_", " ").title())
            elif source == "MPL":
                display_name = MPL_DISPLAY_NAMES.get(full_name, full_name.upper())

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

    return result


def _parse_fvg_alert(
    ticker: str, parts: list[str], message: str = ""
) -> Optional[ParsedZoneAlertDict]:
    """
    Parse FVG (Fair Value Gap) alert.

    Format: FVG|MES1!|bull|6050|6045
    """
    if len(parts) < 3:
        log_warning(f"Skipping invalid FVG alert: missing parts. Message: {message}")
        return None

    try:
        zone_type = parts[0].lower()  # bull or bear
        top_price = float(parts[1])
        bottom_price = float(parts[2])
    except (ValueError, IndexError) as e:
        log_warning(f"Skipping invalid FVG alert values: {e}. Message: {message}")
        return None

    return ParsedZoneAlertDict(
        type="zone",
        zone_type=f"{zone_type}_fvg",
        ticker=ticker,
        top_price=top_price,
        bottom_price=bottom_price,
        source="FVG",
    )


def _parse_fvg_active_alert(ticker: str, parts: list[str]) -> Optional[ParsedZonesAlertDict]:
    """
    Parse FVGACTIVE (all currently active/unfilled FVG zones).

    Format: FVGACTIVE|MES1!|bull|6045|6040;bear|6080|6075;bear|6090|6085
    """
    if len(parts) < 1 or not parts[0]:
        return None

    # Parts come in as a single string with semicolon separators
    zones_str = "|".join(parts)  # Rejoin in case pipe was in data
    zone_entries = zones_str.split(";")

    zones: list[ParsedZoneItemDict] = []
    for entry in zone_entries:
        entry_parts = entry.split("|")
        if len(entry_parts) < 3:
            continue

        try:
            direction = entry_parts[0].lower()  # bull or bear
            top_price = float(entry_parts[1])
            bottom_price = float(entry_parts[2])

            zone_type = "demand" if direction == "bull" else "supply"

            zones.append(
                ParsedZoneItemDict(
                    zone_type=zone_type, top_price=top_price, bottom_price=bottom_price
                )
            )
        except (ValueError, IndexError):
            continue

    if not zones:
        return None

    return ParsedZonesAlertDict(type="zones", ticker=ticker, zones=zones, source="FVG")


def _parse_fvg_fill_alert(
    ticker: str, parts: list[str], message: str = ""
) -> Optional[ParsedZoneFillAlertDict]:
    """
    Parse FVGFILL (notification that an FVG zone was filled/mitigated).

    Format: FVGFILL|MES1!|bull|6050|6045
    """
    if len(parts) < 3:
        log_warning(f"Skipping invalid FVGFILL alert: missing parts. Message: {message}")
        return None

    try:
        direction = parts[0].lower()  # bull or bear
        top_price = float(parts[1])
        bottom_price = float(parts[2])

        zone_type = "demand" if direction == "bull" else "supply"

        return ParsedZoneFillAlertDict(
            type="zone_fill",
            ticker=ticker,
            zone_type=zone_type,
            direction=direction,
            top_price=top_price,
            bottom_price=bottom_price,
            source="FVG",
        )
    except (ValueError, IndexError) as e:
        log_warning(f"Skipping invalid FVGFILL alert values: {e}. Message: {message}")
        return None


def _parse_ma_alert(
    ticker: str, parts: list[str], message: str = ""
) -> Optional[ParsedSingleLevelAlertDict]:
    """
    Parse MA (Moving Average) alert.

    Formats supported:
    1. Level update: MA|MES1!|5m8EMA|6048.75
    2. Approach alert: MA|SPX||approaching 8d EMA|6885 (skipped)
    3. Cross signal: MA|MES1!|bearish|Death Cross|6939.25 (skipped - signal, not level)
    """
    if len(parts) < 2:
        log_warning(f"Skipping invalid MA alert: missing parts. Message: {message}")
        return None

    # Check if this is an approach alert (format: ||approaching...)
    # parts[0] will be empty string (direction field) for approach alerts
    if parts[0] == "" or (parts[0] and "approaching" in parts[0].lower()):
        # This is an approach alert, not a level update
        # These are more like signal alerts - skip for now
        log_debug(f"Skipping MA approach alert (not a level update): {message}")
        return None

    # Check if this is a cross signal alert (format: MA|ticker|direction|Cross Name|price)
    # Direction will be "bullish" or "bearish", and parts[1] will be non-numeric (e.g., "Death Cross")
    if parts[0].lower() in ("bullish", "bearish"):
        # This is a MA crossover signal (Death Cross, Golden Cross, etc.)
        # Not a level update - skip gracefully
        log_debug(f"Skipping MA cross signal (not a level update): {message}")
        return None

    # Standard level update format
    try:
        ma_name = parts[0]  # e.g., "5m8EMA", "D21EMA"
        price = float(parts[1])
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


def _parse_rvw_alert(
    ticker: str, parts: list[str], message: str = ""
) -> Optional[ParsedSingleLevelAlertDict]:
    """
    Parse RVW (Rolling VWAP) alert.

    Two formats supported:
    1. Level update: RVW|MES1!|D|6045.25
    2. Approach alert: RVW|SPX||approaching Daily VWAP|6045
    """
    if len(parts) < 2:
        log_warning(f"Skipping invalid RVW alert: missing parts. Message: {message}")
        return None

    # Check if this is an approach alert (format: ||approaching...)
    # parts[0] will be empty string (direction field) for approach alerts
    if parts[0] == "" or (parts[0] and "approaching" in parts[0].lower()):
        # This is an approach alert, not a level update
        # These are more like signal alerts - skip for now
        log_debug(f"Skipping RVW approach alert (not a level update): {message}")
        return None

    # Standard level update format
    try:
        period = parts[0]  # e.g., "D", "W", "M", "Q", "Y", "D+1", "D-2"
        price = float(parts[1])
    except (ValueError, IndexError) as e:
        log_warning(f"Skipping invalid RVW alert values: {e}. Message: {message}")
        return None

    display_name = RVW_DISPLAY_NAMES.get(period, f"{period} VWAP")

    # Create safe name for storage (replace + and - for database compatibility)
    safe_name = f"rvw_{period.lower().replace('+', 'p').replace('-', 'm')}"

    return ParsedSingleLevelAlertDict(
        type="level",
        level_type="vwap",
        ticker=ticker,
        name=safe_name,
        display_name=display_name,
        price=price,
        source="RVW",
    )


def _parse_dvw_alert(
    ticker: str, parts: list[str], message: str = ""
) -> Optional[ParsedSingleLevelAlertDict]:
    """
    Parse DVW (Daily VWAP 1-3 day) alert.

    Two formats supported:
    1. Level update: DVW|MES1!|2D|6042.75
    2. Approach alert: DVW|SPX||approaching 2d VWAP|6042
    """
    if len(parts) < 2:
        log_warning(f"Skipping invalid DVW alert: missing parts. Message: {message}")
        return None

    # Check if this is an approach alert (format: ||approaching...)
    # parts[0] will be empty string (direction field) for approach alerts
    if parts[0] == "" or (parts[0] and "approaching" in parts[0].lower()):
        # This is an approach alert, not a level update
        # These are more like signal alerts - skip for now
        log_debug(f"Skipping DVW approach alert (not a level update): {message}")
        return None

    # Standard level update format
    try:
        period = parts[0]  # e.g., "1D", "2D", "3D"
        price = float(parts[1])
    except (ValueError, IndexError) as e:
        log_warning(f"Skipping invalid DVW alert values: {e}. Message: {message}")
        return None

    display_name = DVW_DISPLAY_NAMES.get(period, f"{period} VWAP")

    return ParsedSingleLevelAlertDict(
        type="level",
        level_type="vwap",
        ticker=ticker,
        name=f"dvw_{period.lower()}",
        display_name=display_name,
        price=price,
        source="DVW",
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


def _parse_conditions_alert(
    ticker: str, parts: list[str], message: str = ""
) -> Optional[ParsedConditionsAlertDict]:
    """
    Parse COND alert (market conditions from conditions-0dte indicator).

    Format: COND|ticker|opinion:6.5|overext:1.8|mom:BearDecel|vol:65|price_dev:1.2
    """
    if not parts or ":" not in parts[0]:
        log_warning(f"Skipping invalid COND alert: expected key:value format. Message: {message}")
        return None

    metrics: dict[str, str] = {}
    for part in parts:
        if ":" in part:
            key, value = part.split(":", 1)
            metrics[key] = value

    # Validate required fields
    required = ["opinion", "overext", "mom", "vol", "price_dev"]
    if not all(k in metrics for k in required):
        log_warning(
            f"Skipping invalid COND alert: missing required fields. Got: {list(metrics.keys())}. Message: {message}"
        )
        return None

    try:
        result: ParsedConditionsAlertDict = {
            "type": "market_conditions",
            "ticker": ticker,
            "opinion_score": float(metrics["opinion"]),
            "overextension": float(metrics["overext"]),
            "momentum_state": metrics["mom"],
            "volatility_percentile": int(metrics["vol"]),
            "price_deviation": float(metrics["price_dev"]),
            "source": "conditions-0dte",
        }

        # Optional fields (new in enhanced version)
        if "vol_surge" in metrics:
            result["volume_surge"] = metrics["vol_surge"] == "1"
        if "structure" in metrics:
            result["price_structure"] = metrics["structure"]
        if "time_mult" in metrics:
            result["time_multiplier"] = float(metrics["time_mult"])
        if "session_pct" in metrics:
            result["session_progress"] = int(metrics["session_pct"])

        # New condition metrics (for qualification gates)
        if "adx" in metrics:
            result["adx"] = float(metrics["adx"])
        if "adx_exhausted" in metrics:
            result["adx_exhausted"] = metrics["adx_exhausted"] == "1"
        if "chop" in metrics:
            result["choppiness"] = float(metrics["chop"])
        if "bull_fading" in metrics:
            result["bull_conviction_fading"] = metrics["bull_fading"] == "1"
        if "bear_fading" in metrics:
            result["bear_conviction_fading"] = metrics["bear_fading"] == "1"

        return result
    except (ValueError, KeyError) as e:
        log_warning(f"Skipping invalid COND alert values: {e}. Message: {message}")
        return None


def parse_trade_alert(message: str) -> ParsedTradeAlertDict:
    """
    Parse trade alert from plain text message.

    Supports formats:
    1. Pipe-delimited REV format: "REV|TICKER|DIRECTION|PATTERN|PRICE"
       - Example: "REV|SPX|bullish|Consolidation Breakout|6935.88"
       - Also supports old 6-field format with score (ignored)
    2. Pipe-delimited MAC format: "MAC|TICKER|DIRECTION|PATTERN|PRICE"
       - Example: "MAC|SPX|bullish|Golden Cross|6935.88"
    3. Pipe-delimited FVGREV format: "FVGREV|TICKER|DIRECTION|ENTRY|REASON|EXTREME|ZONE_LOW|ZONE_HIGH"
       - Example: "FVGREV|SPX|bullish|6911.5|Demand zone reversal|6905|6875|6900"
       - Includes metadata with cancel_pending_price, zone_low, zone_high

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

            # Second segment is the ticker
            ticker_part = parts[1].replace("!", "")
            if ticker_part:
                result["ticker"] = ticker_part

            # Parse based on source type
            if result["source"] in ("REV", "REVM") and len(parts) >= 5:
                # New format: REV|TICKER|DIRECTION|PATTERN|PRICE (5 fields)
                # Old format: REV|TICKER|DIRECTION|PATTERN|SCORE|PRICE (6 fields, score ignored)
                result["direction"] = parts[2].lower()
                result["pattern_type"] = parts[3]
                if len(parts) >= 6:
                    # Old format with score field — ignore score, take price from parts[5]
                    try:
                        result["price"] = float(parts[5])
                    except (ValueError, TypeError):
                        pass
                else:
                    # New format — price is parts[4]
                    try:
                        result["price"] = float(parts[4])
                    except (ValueError, TypeError):
                        pass
                return result  # Fully parsed, no need for fallback parsing

            elif result["source"] == "MAC" and len(parts) >= 5:
                # MAC format: MAC|TICKER|DIRECTION|PATTERN|PRICE
                result["direction"] = parts[2].lower()
                result["pattern_type"] = parts[3]
                try:
                    result["price"] = float(parts[4])
                except (ValueError, TypeError):
                    pass
                return result  # Fully parsed, no need for fallback parsing

            elif result["source"] == "ORB" and len(parts) >= 4:
                # New format: ORB|TICKER|DIRECTION|PRICE (4 fields)
                # Old format: ORB|TICKER|DIRECTION|SCORE|PRICE (5 fields, score ignored)
                result["direction"] = parts[2].lower()
                result["pattern_type"] = "ORB"
                if len(parts) >= 5:
                    # Old format with score field — ignore score, take price from parts[4]
                    try:
                        result["price"] = float(parts[4])
                    except (ValueError, TypeError):
                        pass
                else:
                    # New format — price is parts[3]
                    try:
                        result["price"] = float(parts[3])
                    except (ValueError, TypeError):
                        pass
                return result  # Fully parsed, no need for fallback parsing

            elif result["source"] == "FVGREV" and len(parts) >= 8:
                # FVGREV format: FVGREV|TICKER|DIRECTION|ENTRY|REASON|EXTREME|ZONE_LOW|ZONE_HIGH
                # Example: FVGREV|SPX|bullish|6911.5|Demand zone reversal|6905|6875|6900
                result["direction"] = parts[2].lower()
                result["pattern_type"] = parts[4]  # Reason text
                try:
                    result["price"] = float(parts[3])  # Entry price
                except (ValueError, TypeError):
                    pass
                # Store FVGREV-specific data in metadata
                try:
                    result["metadata"] = {
                        "cancel_pending_price": float(parts[5]),  # Extreme (stop reference)
                        "zone_low": float(parts[6]),
                        "zone_high": float(parts[7]),
                    }
                except (ValueError, TypeError):
                    log_warning(f"FVGREV parse error: could not parse zone data from {parts}")
                return result  # Fully parsed, no need for fallback parsing

            # Fallback for other pipe-delimited formats
            if len(parts) > 2:
                remaining_message = " ".join(parts[2:])
                message = remaining_message

    # Extract ticker (e.g., MES1!, NQ1!, SPX, ES) if not already extracted
    if not result["ticker"]:
        ticker_match = re.search(r"\b([A-Z]{2,4}\d?!?)\b", message)
        if ticker_match:
            # Normalize: remove exclamation mark for consistency
            result["ticker"] = ticker_match.group(1).replace("!", "")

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

    # Determine source based on content (only if not already extracted from pipe-delimited format)
    if not result["source"]:
        if "pb reversal" in msg_lower or result["pattern_type"] in [
            "pin_bar",
            "engulfing",
            "reversal",
        ]:
            result["source"] = "REV"
        elif result["pattern_type"] and result["pattern_type"].startswith("level_"):
            result["source"] = "KDL"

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


# Testing
if __name__ == "__main__":
    log_info("=== KDL/MPL Tests (batch key:value format) ===")

    test_kdl = "KDL|MES1!|sett:6050|ph:6075|pl:5980|phb:6027"
    result = parse_level_alert(test_kdl)
    log_info(f"KDL: {result}")

    test_mpl = "MPL|MES1!|poc:6045|vah:6060|val:6030"
    result = parse_level_alert(test_mpl)
    log_info(f"MPL: {result}")

    log_info("\n=== FVG Tests (zone format) ===")

    test_fvg_bull = "FVG|MES1!|bull|6050|6045"
    result = parse_level_alert(test_fvg_bull)
    log_info(f"FVG Bull: {result}")

    test_fvg_bear = "FVG|MES1!|bear|6080|6075"
    result = parse_level_alert(test_fvg_bear)
    log_info(f"FVG Bear: {result}")

    log_info("\n=== FVGACTIVE Tests ===")

    test_fvg_active = "FVGACTIVE|MES1!|bull|6045|6040;bear|6080|6075;bear|6090|6085"
    result = parse_level_alert(test_fvg_active)
    log_info(f"FVGACTIVE: {result}")

    log_info("\n=== FVGFILL Tests ===")

    test_fvg_fill = "FVGFILL|MES1!|bull|6050|6045"
    result = parse_level_alert(test_fvg_fill)
    log_info(f"FVGFILL: {result}")

    log_info("\n=== MA Tests (single level format) ===")

    test_ma = "MA|MES1!|5m8EMA|6048.75"
    result = parse_level_alert(test_ma)
    log_info(f"MA 5m8EMA: {result}")

    test_ma_daily = "MA|MES1!|D21EMA|6100.50"
    result = parse_level_alert(test_ma_daily)
    log_info(f"MA D21EMA: {result}")

    log_info("\n=== RVW Tests (Rolling VWAP) ===")

    test_rvw_d = "RVW|MES1!|D|6045.25"
    result = parse_level_alert(test_rvw_d)
    log_info(f"RVW Daily: {result}")

    test_rvw_w = "RVW|MES1!|W|6030.00"
    result = parse_level_alert(test_rvw_w)
    log_info(f"RVW Weekly: {result}")

    test_rvw_dev = "RVW|MES1!|D+2|6075.00"
    result = parse_level_alert(test_rvw_dev)
    log_info(f"RVW +2σ: {result}")

    test_rvw_dev_neg = "RVW|MES1!|D-1|6020.00"
    result = parse_level_alert(test_rvw_dev_neg)
    log_info(f"RVW -1σ: {result}")

    log_info("\n=== DVW Tests (Daily VWAP 1-3 day) ===")

    test_dvw_1d = "DVW|MES1!|1D|6045.00"
    result = parse_level_alert(test_dvw_1d)
    log_info(f"DVW 1-Day: {result}")

    test_dvw_2d = "DVW|MES1!|2D|6042.75"
    result = parse_level_alert(test_dvw_2d)
    log_info(f"DVW 2-Day: {result}")

    log_info("\n=== PRICE Tests (trade management) ===")

    test_price_1m = "PRICE|SPX|1m|6045.25"
    result = parse_level_alert(test_price_1m)
    log_info(f"PRICE 1m: {result}")

    test_price_5m = "PRICE|SPX|5m|6048.00"
    result = parse_level_alert(test_price_5m)
    log_info(f"PRICE 5m: {result}")

    log_info("\n=== Trade Alert Tests ===")

    test_trades = [
        "REV|MES1|bullish|Pin Bar|75|6045.00",
        "REV|SPX|bearish|Engulfing|82|6935.88",
        "REV|NQ1|bullish|Consolidation Breakout|65|21500.00",
    ]

    for trade in test_trades:
        trade_result = parse_trade_alert(trade)
        log_info(f"Trade: {trade_result}")

    log_info("\n=== MAC (MA Cross) Trade Alert Tests ===")

    test_mac_alerts = [
        "MAC|MES1!|bullish|Golden Cross|6048.75",
        "MAC|SPX|bearish|Death Cross|5975.50",
    ]

    for mac_alert in test_mac_alerts:
        # First check routing
        is_level = is_level_alert(mac_alert)
        log_info(f"MAC is_level_alert: {is_level} (should be False)")

        # Then parse
        trade_result = parse_trade_alert(mac_alert)
        log_info(f"MAC Trade: {trade_result}")
