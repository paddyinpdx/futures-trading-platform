"""
Alert Parser - Private module for parsing TradingView alerts

Parses incoming TradingView webhook alerts:
- Context alerts (pipe-delimited): KDL|..., POC|..., MA|..., SUP|..., RES|..., etc.
- Trade alerts (pipe-delimited): REV|..., MAC|..., etc.

Alert Categories:
- TRADE: REV, REVM, MAC, ORB, FVGREV, FVGMO, HLS (actionable, may trigger trades)
- CONTEXT: KDL, POC, MA, RVW, DVW, COND, PRICE, SUP, RES, SUPFILL, RESFILL (market data)
- PROXIMITY: Unknown sources (informational, stored in level_alerts)

Context Alert Prefixes:
- KDL: Key Daily Levels (prior day OHLC, overnight H/L, etc.)
- POC: Volume Profile POC
- MA:  Moving Averages (EMAs, SMAs at various timeframes)
- RVW: Rolling VWAP (daily, weekly, monthly, quarterly, yearly)
- 2DVW: 2-Day VWAP
- SUP: S/R consolidation zone (support - breakout up)
- RES: S/R consolidation zone (resistance - breakout down)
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
    TradeAlertMetadataDict,
    ParsedZoneFillAlertDict,
    ParsedZoneNewAlertDict,
)
from utils.logger import log_debug, log_warning
from utils.ticker import normalize_ticker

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
    "D50SMA": "Daily 50 SMA",
    "D200SMA": "Daily 200 SMA",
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

# Display names for POC (Volume Profile POC)
POC_DISPLAY_NAMES = {
    "poc": "POC",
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
        True if this is a context alert (KDL, POC, MA, etc.)
        False if this is a trade alert (REV, REVM, MAC, etc.) or unknown
    """
    if "|" not in message:
        return False

    parts = message.split("|")
    alert_type = parts[0].strip().upper()

    # Whitelist of indicators that generate trade alerts
    # All other indicators generate context alerts
    trade_alert_sources = {
        "REV",  # Reversal alerts from indicator
        "REVM",  # Manual reversal alerts from UI
        "MAC",  # MA Cross alerts (golden/death crosses)
        "ORB",  # Opening Range Breakout alerts
        "FVGREV",  # FVG Reversal alerts (demand/supply zone reversals)
        "HLS",  # Prior RTH High/Low Scalp (internal level touch alerts)
    }

    # If from a trade alert source, this is NOT a context alert
    if alert_type in trade_alert_sources:
        return False

    # Everything else is a context alert (MA, RVW, 2DVW, FVG, KDL, POC, etc.)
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
    - POC|MES1!|poc:6045                  (Volume Profile POC)
    - MA|MES1!|5m8EMA|6048.75             (Moving Average)
    - RVW|MES1!|D|6045.25                 (Rolling VWAP)
    - 2DVW|MES1!|6042.75                  (2-Day VWAP)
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
    # Normalize ticker: MES1! → MES, MNQ1! → MNQ, SPX → SPX
    ticker = normalize_ticker(parts[1])

    result: Optional[ParsedContextAlertResult] = None

    # Key Daily Levels (batch, key:value format)
    if alert_type == "KDL":
        result = _parse_level_alert("static", ticker, parts[2:], level_names, source="KDL")
        if result:
            result["source"] = "KDL"

    # Volume Profile POC (batch, key:value format)
    elif alert_type == "POC":
        result = _parse_level_alert("static", ticker, parts[2:], level_names, source="POC")
        if result:
            result["source"] = "POC"

    elif alert_type == "FVGNEW":
        result = _parse_fvg_new_alert(ticker, parts[2:], message)

    elif alert_type == "FVGFILL":
        result = _parse_fvg_fill_alert(ticker, parts[2:], message)

    # S/R consolidation zones (SUP = support, RES = resistance)
    elif alert_type in ("SUP", "RES"):
        zone_type = "support" if alert_type == "SUP" else "resistance"
        result = _parse_sr_zone_alert(ticker, parts[2:], message, zone_type, alert_type)

    # S/R zone invalidation (SUPFILL = support filled, RESFILL = resistance filled)
    elif alert_type in ("SUPFILL", "RESFILL"):
        zone_type = "support" if alert_type == "SUPFILL" else "resistance"
        result = _parse_sr_zone_fill_alert(ticker, parts[2:], message, zone_type, alert_type)

    # Moving Averages (single level format)
    elif alert_type == "MA":
        result = _parse_ma_alert(ticker, parts[2:], message)

    # Rolling VWAP (single level format)
    elif alert_type == "RVW":
        result = _parse_rvw_alert(ticker, parts[2:], message)

    # 2-Day VWAP (single level format)
    elif alert_type == "2DVW":
        result = _parse_2dvw_alert(ticker, parts[2:], message)

    # Price update (for trade management)
    elif alert_type == "PRICE":
        result = _parse_price_alert(ticker, parts[2:], message)

    # Conditions (reversal setup conditions)
    elif alert_type == "COND":
        result = _parse_conditions_alert(ticker, parts[2:], message)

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


def _parse_level_alert(
    alert_type: str,
    ticker: str,
    data_parts: list[str],
    level_names: dict[str, str],
    source: Optional[str] = None,
) -> ParsedLevelsAlertDict:
    """Parse KDL or POC level alert (batch key:value format)."""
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
            if source == "KDL":
                display_name = KDL_DISPLAY_NAMES.get(full_name, full_name.replace("_", " ").title())
            elif source == "POC":
                display_name = POC_DISPLAY_NAMES.get(full_name, full_name.upper())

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

        return ParsedZoneNewAlertDict(
            type="zone_new",
            ticker=ticker,
            zone_type=zone_type,
            top_price=top_price,
            bottom_price=bottom_price,
            source="FVGNEW",
        )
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

        return ParsedZoneFillAlertDict(
            type="zone_fill",
            ticker=ticker,
            zone_type=zone_type,
            direction=zone_type,
            top_price=top_price,
            bottom_price=bottom_price,
            source="FVGFILL",
        )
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
        # These are approach alerts, not level updates - skip for now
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
        price = float(parts[0])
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


def _parse_conditions_alert(
    ticker: str, parts: list[str], message: str = ""
) -> Optional[ParsedConditionsAlertDict]:
    """
    Parse COND alert (market conditions).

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
            "source": "COND",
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
    1. Pipe-delimited REV format (new): "REV|TICKER|DIR|PATTERN|CONF|O|H|L|C"
       - Example: "REV|MES1|bullish|Engulfment|78|6950.25|6965.50|6948.00|6963.25"
       - OHLC = alert candle; stored in metadata for analysis
    2. Pipe-delimited REV format (legacy): "REV|TICKER|DIR|PATTERN|PRICE[|STOP|CONFIRM_TIME[|CONFIDENCE]]"
       - Example: "REV|SPX|bullish|Consolidation Breakout|6935.88"
    3. Pipe-delimited MAC format: "MAC|TICKER|DIRECTION|PATTERN|PRICE"
       - Example: "MAC|SPX|bullish|Golden Cross|6935.88"
    4. Pipe-delimited FVGREV format: "FVGREV|TICKER|DIRECTION|ENTRY|REASON|EXTREME|ZONE_LOW|ZONE_HIGH|CONFIRM_TIME"
       - Example: "FVGREV|SPX|bullish|6911.5|Demand zone reversal|6905|6875|6900|09:45"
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
            ticker_part = normalize_ticker(parts[1])
            if ticker_part:
                result["ticker"] = ticker_part

            # Parse based on source type
            if result["source"] in ("REV", "REVM") and len(parts) >= 5:
                result["direction"] = parts[2].lower()
                result["pattern_type"] = parts[3]

                if len(parts) >= 9:
                    # New format: REV|TICKER|DIR|PATTERN|CONF|O|H|L|C[|CONFIRM_TIME]
                    try:
                        confidence = float(parts[4])
                        alert_candle_open = float(parts[5])
                        alert_candle_high = float(parts[6])
                        alert_candle_low = float(parts[7])
                        alert_candle_close = float(parts[8])
                        # Price field = alert candle close (reference price)
                        result["price"] = alert_candle_close
                        metadata: TradeAlertMetadataDict = {
                            "confidence": confidence,
                            "alert_candle_open": alert_candle_open,
                            "alert_candle_high": alert_candle_high,
                            "alert_candle_low": alert_candle_low,
                            "alert_candle_close": alert_candle_close,
                        }
                        if len(parts) >= 10 and parts[9].strip():
                            metadata["confirm_time"] = parts[9].strip()
                        result["metadata"] = metadata
                    except (ValueError, TypeError):
                        log_warning(f"REV parse error: could not parse OHLC from {parts}")
                else:
                    # Legacy format: REV|TICKER|DIR|PATTERN|PRICE[|STOP|CONFIRM_TIME[|CONFIDENCE]]
                    try:
                        result["price"] = float(parts[4])
                    except (ValueError, TypeError):
                        pass
                    if len(parts) >= 7:
                        try:
                            result["metadata"] = {
                                "cancel_pending_price": float(parts[5]),
                                "confirm_time": parts[6],
                            }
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
                # Format: ORB|TICKER|DIRECTION|PRICE
                result["direction"] = parts[2].lower()
                result["pattern_type"] = "ORB"
                try:
                    result["price"] = float(parts[3])
                except (ValueError, TypeError):
                    pass
                return result  # Fully parsed, no need for fallback parsing

            elif result["source"] == "FVGREV" and len(parts) >= 9:
                # FVGREV format: FVGREV|TICKER|DIR|ENTRY|REASON|EXTREME|ZONE_LOW|ZONE_HIGH|CONFIRM_TIME
                # Example: FVGREV|SPX|bullish|6911.5|Demand zone reversal|6905|6875|6900|09:45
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
                        "confirm_time": parts[8],
                    }
                except (ValueError, TypeError):
                    log_warning(f"FVGREV parse error: could not parse zone data from {parts}")
                return result  # Fully parsed, no need for fallback parsing

            elif result["source"] == "FVGMO" and len(parts) >= 6:
                # FVGMO format: FVGMO|TICKER|DIRECTION|ENTRY|ZONE_HIGH|ZONE_LOW
                # Example: FVGMO|MES1|bullish|6050.25|6055.00|6045.00
                result["direction"] = parts[2].lower()
                result["pattern_type"] = "FVG MO"
                try:
                    result["price"] = float(parts[3])  # Entry price
                except (ValueError, TypeError):
                    pass
                try:
                    result["metadata"] = {
                        "zone_high": float(parts[4]),
                        "zone_low": float(parts[5]),
                    }
                except (ValueError, TypeError):
                    log_warning(f"FVGMO parse error: could not parse zone data from {parts}")
                return result  # Fully parsed, no need for fallback parsing

            elif result["source"] == "HLS" and len(parts) >= 4:
                # HLS format: HLS|TICKER|DIRECTION|LEVEL_NAME touch at PRICE
                # Example: HLS|MES|bearish|PrevHigh touch at 6050.25
                result["direction"] = parts[2].lower()
                # Extract level name and price from parts[3]
                # Format: "PrevHigh touch at 6050.25"
                touch_text = parts[3]
                touch_match = re.match(r"(.+?)\s+touch\s+at\s+([\d.]+)", touch_text)
                if touch_match:
                    result["pattern_type"] = touch_match.group(1)
                    try:
                        result["price"] = float(touch_match.group(2))
                    except (ValueError, TypeError):
                        pass
                else:
                    result["pattern_type"] = touch_text
                return result  # Fully parsed, no need for fallback parsing

            # Fallback for other pipe-delimited formats
            if len(parts) > 2:
                remaining_message = " ".join(parts[2:])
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
