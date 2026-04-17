"""
Trade Alert Qualification - Private module for trade alert qualification

DO NOT IMPORT DIRECTLY - use TradeService public API instead.

Processes trade alerts through toggleable binary gates, then operational gates.
No scoring pipeline — just: did the indicator see a pattern? Are any gates blocking?
"""

from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import datetime, time, tzinfo
from typing import Callable, Optional, cast

from constants.market import PT_TZ, RTH_OPEN_TIME
from utils.instruments import is_market_open

from domain.types import (
    OpposingConvictionDetailsDict,
    FVGZoneDict,
    LevelsDict,
    MarketConditionsDict,
    NearestLevelDict,
    ParsedTradeAlertDict,
    QualificationConfigDict,
    QualificationTraceDict,
    TradeGatesConfigDict,
)
from utils.trace_builder import QualificationTrace

from ._level_tag import get_on_session_start, is_on_session
from ._level_tiers import (
    CLUSTER_DISTANCE,
    CONGESTION_DISTANCE,
    DEFAULT_ESTABLISHED_DISTANCE,
    CongestionBlockingLevel,
    check_congestion,
    convert_sibling_levels,
    distance_multiplier_for_ticker,
    resample_to_5m_closes,
)
from utils.indicators import build_candles_ohlc_from_ticks


def _format_time_pt(dt: datetime) -> str:
    """Format datetime as 'HH:MM PT' for display."""
    pt_time = dt.astimezone(PT_TZ)
    return pt_time.strftime("%H:%M PT")


# --- FVGREV Power Candle Negation (hardcoded constants) ---
_NEG_MIN_BODY_MES = 36.0  # MES base points; scaled 2.5x for NQ/MNQ
_NEG_LOOKBACK_BARS = 10
_NEG_MIN_MULTIPLE = 1.5  # power candle body must be >= this × avg body of lookback


def _check_power_candle_negation(
    price_series: list[tuple[datetime, float]],
    alert_time: datetime,
    direction: str,
    ticker: str,
) -> Optional[str]:
    """Check if a power candle negation blocks this FVGREV direction.

    Returns a description string if blocked, None if no negation found.
    """
    min_body = _NEG_MIN_BODY_MES * distance_multiplier_for_ticker(ticker)

    candles = build_candles_ohlc_from_ticks(price_series, interval_minutes=60)
    if len(candles) < 3:
        return None

    completed = [(t, o, h, l, c) for t, o, h, l, c in candles if t <= alert_time]
    if len(completed) < 3:
        return None

    alert_pt = alert_time.astimezone(PT_TZ)
    in_on = is_on_session(alert_pt.hour, alert_pt.minute)
    if in_on:
        session_start = get_on_session_start(alert_pt)
    else:
        session_start = alert_pt.replace(
            hour=RTH_OPEN_TIME.hour, minute=RTH_OPEN_TIME.minute, second=0, microsecond=0
        )

    # Scan completed candles for negation pattern (most recent first).
    # The negation must complete in the current session, but the power candle
    # can be in the prior session (cross-session spanning).
    bars_past_session = 0
    for i in range(len(completed) - 1, 1, -1):
        candle_time = completed[i][0].astimezone(PT_TZ)

        if candle_time < session_start:
            bars_past_session += 1
            if bars_past_session > 2:
                break

        pc_time, pc_open, _, _, pc_close = completed[i - 1]  # potential power candle
        pc_body = abs(pc_close - pc_open)
        pc_is_bull = pc_close > pc_open

        if pc_body < min_body:
            continue

        # Compute avg body of lookback bars before the power candle
        lookback_start = max(0, i - 1 - _NEG_LOOKBACK_BARS)
        lookback_end = i - 1  # exclusive of power candle itself
        if lookback_end <= lookback_start:
            continue
        body_sum = sum(
            abs(completed[j][4] - completed[j][1])  # abs(close - open)
            for j in range(lookback_start, lookback_end)
        )
        avg_body = body_sum / (lookback_end - lookback_start)
        if avg_body > 0 and pc_body < avg_body * _NEG_MIN_MULTIPLE:
            continue

        # Case A: single bar negation (bar at index i)
        neg_time, neg_open, _, _, neg_close = completed[i]
        neg_body = abs(neg_close - neg_open)
        neg_is_bull = neg_close > neg_open
        if neg_is_bull != pc_is_bull and neg_body >= pc_body:
            block_dir = "bullish" if pc_is_bull else "bearish"
            if block_dir == direction:
                pc_pt = pc_time.astimezone(PT_TZ).strftime("%H:%M")
                neg_pt = neg_time.astimezone(PT_TZ).strftime("%H:%M")
                return (
                    f"{'Green' if pc_is_bull else 'Red'} power candle @{pc_pt} "
                    f"(body={pc_body:.1f}) negated by @{neg_pt} "
                    f"(body={neg_body:.1f}) — blocks {block_dir}"
                )

        # Case B: two-bar negation (bars at i and i+1)
        # The second negation bar must be in the current session
        if i + 1 < len(completed) and completed[i + 1][0].astimezone(PT_TZ) >= session_start:
            _, neg2_open, _, _, neg2_close = completed[i + 1]
            neg2_body = abs(neg2_close - neg2_open)
            neg2_is_bull = neg2_close > neg2_open
            # Sum opposing-direction bodies only
            opp_body = 0.0
            if neg_is_bull != pc_is_bull:
                opp_body += neg_body
            if neg2_is_bull != pc_is_bull:
                opp_body += neg2_body
            if opp_body >= pc_body:
                block_dir = "bullish" if pc_is_bull else "bearish"
                if block_dir == direction:
                    pc_pt = pc_time.astimezone(PT_TZ).strftime("%H:%M")
                    return (
                        f"{'Green' if pc_is_bull else 'Red'} power candle @{pc_pt} "
                        f"(body={pc_body:.1f}) negated over 2 bars "
                        f"(opp_body={opp_body:.1f}) — blocks {block_dir}"
                    )

    return None


@dataclass
class TradeAlertQualificationResult:
    """Result of trade alert qualification pipeline."""

    action: str  # "trade" or "skip"
    tags: list[str] = field(default_factory=list)
    skip_reason: Optional[str] = None

    # Context for analysis
    nearest_support: Optional[NearestLevelDict] = None
    nearest_resistance: Optional[NearestLevelDict] = None

    # Qualification trace for visualization (table format)
    qualification_trace: Optional[QualificationTraceDict] = None

    # Blocking level details when level congestion gate blocks
    congestion_levels: Optional[list[CongestionBlockingLevel]] = None

    # Opposing conviction details (always included when gate runs with data)
    opposing_conviction_details: Optional[OpposingConvictionDetailsDict] = None

    # When set, open with fewer contracts than profile quantity (contract limit constraint)
    adjusted_quantity: Optional[int] = None

    # Qualification gate logs (LC gate filter messages, etc.)
    qualification_logs: Optional[list[str]] = None

    def to_dict(self) -> dict[str, object]:
        result: dict[str, object] = {
            "action": self.action,
            "tags": self.tags,
            "skip_reason": self.skip_reason,
            "nearest_support": self.nearest_support,
            "nearest_resistance": self.nearest_resistance,
            "qualification_trace": self.qualification_trace,
        }
        if self.congestion_levels is not None:
            result["congestion_levels"] = self.congestion_levels
        if self.opposing_conviction_details is not None:
            result["opposing_conviction_details"] = self.opposing_conviction_details
        if self.adjusted_quantity is not None:
            result["adjusted_quantity"] = self.adjusted_quantity
        if self.qualification_logs:
            result["qualification_logs"] = self.qualification_logs
        return result


@dataclass
class TradeGatingContext:
    """
    Per-alert context for trade gating checks (Stages 8-13).

    Built by the caller (AlertQualifierSubscriber) and passed to qualifier.process().
    Keeps the qualifier synchronous and pure — no DB access.
    """

    current_time: datetime  # For market hours + last entry time
    open_contracts: int  # Sum of initial_quantity across open trades
    max_open_contracts: int  # Applicable limit (RTH or overnight, pre-resolved by caller)
    position_quantity: int  # From profile.position.quantity (desired qty per trade)
    last_entry_time_during_rth: Optional[str]  # "HH:MM" from profile, None = skip check
    system_timezone: str  # For market hours check
    opposing_contracts: int = 0  # Contracts in opposite direction to alert
    is_overnight: bool = False  # True when outside RTH — margin limit applies to total contracts
    allow_opening_trades_during_extended_hours: bool = False  # From profile management settings
    allowed_windows: list[tuple[int, int]] = field(
        default_factory=list
    )  # Pre-computed (start_minutes, end_minutes) pairs from profile


class TradeAlertQualifier:
    """
    Configurable trade alert qualification engine.

    Processes trade alerts through:
    1. Data assessment (what context is available)
    2. Qualification gates (toggleable binary checks)
    3. Operational gates (market hours, max trades, etc.)

    All gates disabled by default. Missing data = gate passes (permissive).
    """

    def __init__(self, config: QualificationConfigDict, tz: tzinfo):
        """
        Initialize qualification engine.

        Args:
            config: Qualification configuration dict (includes gates)
            tz: Timezone for time-based rules
        """
        self.config = config
        self.tz = tz

    def process(
        self,
        alert: ParsedTradeAlertDict,
        levels: LevelsDict,
        current_price: float,
        level_ticker: str,
        fvg_zones: Optional[list[FVGZoneDict]] = None,
        override_config: Optional[QualificationConfigDict] = None,
        market_conditions: Optional[MarketConditionsDict] = None,
        get_price_func: Optional[Callable[[str], Optional[float]]] = None,
        alert_time: Optional[datetime] = None,
        gating_context: Optional[TradeGatingContext] = None,
        price_series: Optional[list[tuple[datetime, float]]] = None,
        sibling_levels: Optional[LevelsDict] = None,
        sibling_price: Optional[float] = None,
        sibling_ticker: Optional[str] = None,
        bb_pctb_series: Optional[list[tuple[datetime, float]]] = None,
    ) -> TradeAlertQualificationResult:
        """
        Process a trade alert through the qualification pipeline.

        Args:
            alert: Trade alert dict with direction, price
            levels: Current levels dict {name: price}
            current_price: Current underlying price
            fvg_zones: Active FVG zones [{direction, top, bottom}]
            override_config: Override qualification config (for backtesting)
            market_conditions: Market conditions dict from conditions indicator
            level_ticker: Ticker that levels are based on
            get_price_func: Function to get current price for a ticker
            alert_time: Alert timestamp
            gating_context: Context for operational gates

        Returns:
            TradeAlertQualificationResult with action and metadata
        """
        # Merge configs
        config = cast(QualificationConfigDict, {**self.config, **(override_config or {})})

        direction = (alert.get("direction") or "").lower()
        tags: list[str] = []
        adjusted_quantity: Optional[int] = None

        # Initialize trace builder
        trace = QualificationTrace(direction)

        # Use the alert price for level evaluation
        level_price = current_price

        # === Stage 0: Data Requirements Check ===
        self._trace_data_completeness(levels, market_conditions, fvg_zones, level_ticker, trace)

        # Find nearest support/resistance for result metadata
        nearest_support = self._find_nearest_level(level_price, levels, "support")
        nearest_resistance = self._find_nearest_level(level_price, levels, "resistance")

        # === Qualification Gates (toggleable binary checks) ===
        gates_config: TradeGatesConfigDict = config.get("gates") or {}
        alert_source = (alert.get("source") or "").upper()
        qual_logs: list[str] = []
        gate_result = self._apply_qualification_gates(
            direction=direction,
            tags=tags,
            gates_config=gates_config,
            market_conditions=market_conditions,
            fvg_zones=fvg_zones,
            levels=levels,
            level_price=level_price,
            level_ticker=level_ticker,
            trace=trace,
            nearest_support=nearest_support,
            nearest_resistance=nearest_resistance,
            alert_source=alert_source,
            alert_time=alert_time,
            price_series=price_series,
            qual_logs=qual_logs,
            sibling_levels=sibling_levels,
            sibling_price=sibling_price,
            sibling_ticker=sibling_ticker,
            bb_pctb_series=bb_pctb_series,
        )
        if gate_result is not None:
            gate_result.qualification_logs = qual_logs or None
            return gate_result

        # === Operational Gates (Stages 8-12) ===
        if gating_context is not None:
            op_result, adjusted_quantity = self._apply_trade_gates(
                alert,
                tags,
                gating_context,
                trace,
                nearest_support,
                nearest_resistance,
            )
            if op_result is not None:
                op_result.qualification_logs = qual_logs or None
                return op_result

        return TradeAlertQualificationResult(
            action="trade",
            tags=tags,
            nearest_support=nearest_support,
            nearest_resistance=nearest_resistance,
            qualification_trace=trace.build("qualified"),
            adjusted_quantity=adjusted_quantity,
            qualification_logs=qual_logs or None,
        )

    def _trace_data_completeness(
        self,
        levels: LevelsDict,
        market_conditions: Optional[MarketConditionsDict],
        fvg_zones: Optional[list[FVGZoneDict]],
        level_ticker: str,
        trace: QualificationTrace,
    ) -> None:
        """Log data availability as the first step in the trace."""
        missing: list[str] = []

        if not levels:
            missing.append("levels")
        else:
            static_level_names = [
                "prior_rth_high",
                "prior_rth_low",
                "settlement",
                "poc",
            ]
            has_static = any(name in levels for name in static_level_names)
            if not has_static:
                missing.append("static_levels")

        if not market_conditions:
            missing.append("conditions")

        if missing:
            trace.add_step(
                "Data Requirements",
                f"⚠️ Missing: {', '.join(missing)}",
                against=f"{level_ticker}:data",
            )
        else:
            available = []
            if levels:
                available.append("levels")
            if market_conditions:
                available.append("conditions")
            if fvg_zones:
                available.append("zones")
            trace.add_step(
                "Data Requirements",
                f"✓ {', '.join(available) if available else 'minimal'}",
                against=f"{level_ticker}:{','.join(available)}",
            )

    def _apply_qualification_gates(
        self,
        direction: str,
        tags: list[str],
        gates_config: TradeGatesConfigDict,
        market_conditions: Optional[MarketConditionsDict],
        fvg_zones: Optional[list[FVGZoneDict]],
        levels: LevelsDict,
        level_price: float,
        level_ticker: str,
        trace: QualificationTrace,
        nearest_support: Optional[NearestLevelDict],
        nearest_resistance: Optional[NearestLevelDict],
        alert_source: str,
        alert_time: Optional[datetime],
        price_series: Optional[list[tuple[datetime, float]]] = None,
        qual_logs: list[str] | None = None,
        sibling_levels: Optional[LevelsDict] = None,
        sibling_price: Optional[float] = None,
        sibling_ticker: Optional[str] = None,
        bb_pctb_series: Optional[list[tuple[datetime, float]]] = None,
    ) -> Optional[TradeAlertQualificationResult]:
        """
        Apply qualification gates (toggleable binary checks).

        Each gate either passes or blocks. No scores. Missing data = pass (permissive).

        Returns:
            TradeAlertQualificationResult if blocked, None if all gates pass.
        """

        def _make_blocked(skip_reason: str) -> TradeAlertQualificationResult:
            return TradeAlertQualificationResult(
                action="skip",
                tags=tags,
                skip_reason=skip_reason,
                nearest_support=nearest_support,
                nearest_resistance=nearest_resistance,
                qualification_trace=trace.build("disqualified"),
            )

        conditions_ticker = level_ticker
        conditions_reported_at: Optional[datetime] = None  # CF is computed, no stored timestamp

        # --- Level Congestion (tier-aware) ---
        congestion_cfg = gates_config.get("level_congestion") or {}
        if congestion_cfg.get("enabled", False):
            congestion_date = alert_time.date() if alert_time else datetime.now(self.tz).date()

            # Prepare absorption data: resample tick prices to 5m bar closes
            absorption_crosses = congestion_cfg.get("absorption_crosses", 3)
            bar_closes: list[tuple[datetime, float]] | None = None
            if absorption_crosses > 0 and price_series and alert_time:
                bar_closes = resample_to_5m_closes(price_series, up_to=alert_time)

            # Resolve distance parameters with ticker-based defaults
            mnq_mult = distance_multiplier_for_ticker(level_ticker)
            cong_dist_raw = cast(Optional[float], congestion_cfg.get("congestion_distance"))
            clust_dist_raw = cast(Optional[float], congestion_cfg.get("cluster_distance"))
            cong_dist = (
                cong_dist_raw if cong_dist_raw is not None else CONGESTION_DISTANCE * mnq_mult
            )
            clust_dist = (
                clust_dist_raw if clust_dist_raw is not None else CLUSTER_DISTANCE * mnq_mult
            )

            # Price establishment filter
            est_lookback = cast(int, congestion_cfg.get("established_lookback_bars", 6))
            est_dist_raw = cast(Optional[float], congestion_cfg.get("established_distance"))
            est_dist = (
                est_dist_raw
                if est_dist_raw is not None
                else DEFAULT_ESTABLISHED_DISTANCE * mnq_mult
            )

            # Merge cross-ticker levels if configured
            merged_levels = dict(levels)
            cross_cfg = congestion_cfg.get("cross_ticker") or {}
            xt_weight = 1.0
            if cross_cfg.get("enabled") and sibling_levels and sibling_price and level_price > 0:
                xt_weight = float(cross_cfg.get("weight", 0.5))
                ratio = level_price / sibling_price
                merged_levels.update(
                    convert_sibling_levels(sibling_levels, ratio, sibling_ticker or "")
                )
                if qual_logs is not None:
                    qual_logs.append(
                        f"LC gate: merged {len(sibling_levels)} cross-ticker levels "
                        f"from {sibling_ticker} (weight={xt_weight}, ratio={ratio:.4f})"
                    )

            congestion_result = check_congestion(
                levels=merged_levels,
                direction=direction,
                reference_price=level_price,
                current_date=congestion_date,
                ticker=level_ticker,
                bar_closes=bar_closes,
                absorption_crosses=absorption_crosses,
                congestion_distance=cong_dist,
                cluster_distance=clust_dist,
                established_lookback_bars=est_lookback,
                established_distance=est_dist,
                qualification_logs=qual_logs,
                cross_ticker_weight=xt_weight,
            )
            if congestion_result:
                congestion_reason = congestion_result["reason"]
                tags.append("gate:level_congestion:blocked")
                trace.add_blocker(
                    "Level Congestion Gate",
                    congestion_reason,
                    against=f"{level_ticker}:levels",
                )
                blocked = _make_blocked(f"level_congestion:{congestion_reason}")
                blocked.congestion_levels = congestion_result["blocking_levels"]
                return blocked
            else:
                trace.add_step(
                    "Level Congestion Gate",
                    "Pass (no significant opposing structure within range)",
                    against=f"{level_ticker}:levels",
                )

        # --- Opposing Conviction (REV/REVM only) ---
        conviction_cfg = gates_config.get("opposing_conviction") or {}
        oc_details = (
            market_conditions.get("opposing_conviction_details") if market_conditions else None
        )
        if conviction_cfg.get("enabled", False):
            mode = conviction_cfg.get("mode", "ratio")
            # Ticker-dependent thresholds (from MNQ vs MES backtest study)
            _oc_threshold_by_ticker = {"MNQ": 0.5, "MES": 0.7}
            threshold = _oc_threshold_by_ticker.get(level_ticker, 0.5)

            if alert_source not in ("REV", "REVM"):
                if qual_logs is not None:
                    qual_logs.append(f"OC gate: skipped (source={alert_source}, REV/REVM only)")
                trace.add_step(
                    "Opposing Conviction Gate",
                    f"N/A (source={alert_source}, REV/REVM only)",
                    against=f"{conditions_ticker}:conviction",
                    reported_at=conditions_reported_at,
                )
            elif market_conditions:
                if mode == "ratio":
                    # Ratio mode: block when opposing_avg / trade_direction_avg >= threshold
                    bull_avg = market_conditions.get("bull_conviction_avg")
                    bear_avg = market_conditions.get("bear_conviction_avg")

                    if bull_avg is not None and bear_avg is not None:
                        if direction == "bullish":
                            opposing_avg, trade_dir_avg = bear_avg, bull_avg
                            side_label = "Bears"
                        else:
                            opposing_avg, trade_dir_avg = bull_avg, bear_avg
                            side_label = "Bulls"

                        MIN_AVG_FLOOR = 0.001
                        if trade_dir_avg < MIN_AVG_FLOOR:
                            trace.add_step(
                                "Opposing Conviction Gate",
                                f"Pass (trade direction avg {trade_dir_avg:.4f} too small)",
                                against=f"{conditions_ticker}:conviction",
                                reported_at=conditions_reported_at,
                            )
                        else:
                            ratio = opposing_avg / trade_dir_avg
                            if ratio >= threshold:
                                tag_suffix = f"{side_label.lower()}_ratio_high"
                                tags.append(f"gate:opposing_conviction:blocked:{tag_suffix}")
                                trace.add_blocker(
                                    "Opposing Conviction Gate",
                                    f"{side_label} ratio {ratio:.2f} >= {threshold} "
                                    f"({direction} trade blocked)",
                                    against=f"{conditions_ticker}:conviction",
                                    reported_at=conditions_reported_at,
                                )
                                if qual_logs is not None:
                                    qual_logs.append(
                                        f"OC gate: BLOCKED — {side_label} ratio "
                                        f"{ratio:.2f} >= {threshold}"
                                    )
                                blocked = _make_blocked(f"opposing_conviction:{tag_suffix}")
                                blocked.opposing_conviction_details = oc_details
                                return blocked
                            else:
                                trace.add_step(
                                    "Opposing Conviction Gate",
                                    f"Pass ({side_label} ratio={ratio:.2f} < {threshold})",
                                    against=f"{conditions_ticker}:conviction",
                                    reported_at=conditions_reported_at,
                                )
                                if qual_logs is not None:
                                    qual_logs.append(
                                        f"OC gate: passed ({side_label} ratio "
                                        f"{ratio:.2f} < {threshold})"
                                    )
                    else:
                        trace.add_step(
                            "Opposing Conviction Gate",
                            "Pass (no conviction avg data)",
                            against=f"{conditions_ticker}:conviction",
                            reported_at=conditions_reported_at,
                        )
                else:
                    # Fading mode: block when opposing side's conviction is NOT fading
                    bull_fading = market_conditions.get("bull_conviction_fading")
                    bear_fading = market_conditions.get("bear_conviction_fading")
                    if bull_fading is not None or bear_fading is not None:
                        if direction == "bullish":
                            if bear_fading is not None and not bear_fading:
                                tags.append("gate:opposing_conviction:blocked:bears_still_strong")
                                trace.add_blocker(
                                    "Opposing Conviction Gate",
                                    "Bears still strong (bullish trade blocked)",
                                    against=f"{conditions_ticker}:conviction",
                                    reported_at=conditions_reported_at,
                                )
                                if qual_logs is not None:
                                    qual_logs.append("OC gate: BLOCKED — bears still strong")
                                blocked = _make_blocked("opposing_conviction:bears_still_strong")
                                blocked.opposing_conviction_details = oc_details
                                return blocked
                            else:
                                trace.add_step(
                                    "Opposing Conviction Gate",
                                    f"Pass (bear_fading={bear_fading})",
                                    against=f"{conditions_ticker}:conviction",
                                    reported_at=conditions_reported_at,
                                )
                                if qual_logs is not None:
                                    qual_logs.append(f"OC gate: passed (bear_fading={bear_fading})")
                        elif direction == "bearish":
                            if bull_fading is not None and not bull_fading:
                                tags.append("gate:opposing_conviction:blocked:bulls_still_strong")
                                trace.add_blocker(
                                    "Opposing Conviction Gate",
                                    "Bulls still strong (bearish trade blocked)",
                                    against=f"{conditions_ticker}:conviction",
                                    reported_at=conditions_reported_at,
                                )
                                if qual_logs is not None:
                                    qual_logs.append("OC gate: BLOCKED — bulls still strong")
                                blocked = _make_blocked("opposing_conviction:bulls_still_strong")
                                blocked.opposing_conviction_details = oc_details
                                return blocked
                            else:
                                trace.add_step(
                                    "Opposing Conviction Gate",
                                    f"Pass (bull_fading={bull_fading})",
                                    against=f"{conditions_ticker}:conviction",
                                    reported_at=conditions_reported_at,
                                )
                                if qual_logs is not None:
                                    qual_logs.append(f"OC gate: passed (bull_fading={bull_fading})")
                    else:
                        trace.add_step(
                            "Opposing Conviction Gate",
                            "Pass (no conviction data)",
                            against=f"{conditions_ticker}:conviction",
                            reported_at=conditions_reported_at,
                        )
            else:
                trace.add_step(
                    "Opposing Conviction Gate",
                    "Pass (no conditions data)",
                    against=f"{conditions_ticker}:conviction",
                    reported_at=conditions_reported_at,
                )

        # --- FVGREV Power Candle Negation (hardcoded, always on) ---
        if alert_source == "FVGREV" and price_series and alert_time:
            negation_reason = _check_power_candle_negation(
                price_series, alert_time, direction, level_ticker
            )
            if negation_reason:
                tags.append("gate:fvgrev_negation:blocked")
                trace.add_blocker(
                    "FVGREV Power Candle Negation",
                    negation_reason,
                    against=f"{level_ticker}:1h_candles",
                )
                if qual_logs is not None:
                    qual_logs.append(f"FVGREV negation gate: BLOCKED — {negation_reason}")
                return _make_blocked("fvgrev_negation:power_candle_negated")
            else:
                trace.add_step(
                    "FVGREV Power Candle Negation",
                    "Pass (no negation pattern in current session)",
                    against=f"{level_ticker}:1h_candles",
                )
        elif alert_source == "FVGREV":
            trace.add_step(
                "FVGREV Power Candle Negation",
                "Pass (no price data available)",
                against=f"{level_ticker}:1h_candles",
            )

        # --- Stage 4: BB %B Trend Gate (FVGREV only) ---
        bb_trend_cfg = gates_config.get("bb_pctb_trend") or {}
        if bb_trend_cfg.get("enabled", False):
            if alert_source == "FVGREV":
                if bb_pctb_series and alert_time:
                    lookback = bb_trend_cfg.get("lookback_bars", 8)
                    threshold = bb_trend_cfg.get("extreme_threshold", 0.80)

                    timestamps = [ts for ts, _ in bb_pctb_series]
                    cutoff = bisect_right(timestamps, alert_time)
                    recent = bb_pctb_series[max(0, cutoff - lookback) : cutoff]

                    if len(recent) >= lookback:
                        avg_pctb = sum(v for _, v in recent) / len(recent)
                        bb_blocked = False
                        bb_reason = ""

                        if direction == "bearish" and avg_pctb > threshold:
                            bb_reason = (
                                f"avg %B {avg_pctb:.3f} > {threshold}"
                                f" ({lookback}-bar), uptrend blocks bearish FVGREV"
                            )
                            bb_blocked = True
                        elif direction == "bullish" and avg_pctb < (1 - threshold):
                            bb_reason = (
                                f"avg %B {avg_pctb:.3f} < {1 - threshold:.2f}"
                                f" ({lookback}-bar), downtrend blocks bullish FVGREV"
                            )
                            bb_blocked = True

                        if bb_blocked:
                            tags.append("gate:bb_pctb_trend:blocked")
                            trace.add_blocker(
                                "BB %B Trend Gate",
                                bb_reason,
                                against=f"{level_ticker}:bb_pctb",
                            )
                            if qual_logs is not None:
                                qual_logs.append(f"BB %B trend gate: BLOCKED — {bb_reason}")
                            return _make_blocked(f"bb_pctb_trend:{bb_reason}")

                        trace.add_step(
                            "BB %B Trend Gate",
                            f"Pass (avg %B={avg_pctb:.3f})",
                            against=f"{level_ticker}:bb_pctb",
                        )
                    else:
                        trace.add_step(
                            "BB %B Trend Gate",
                            f"Pass (insufficient data: {len(recent)}/{lookback})",
                            against=f"{level_ticker}:bb_pctb",
                        )
                else:
                    trace.add_step(
                        "BB %B Trend Gate",
                        "Pass (no BB %B data)",
                        against=f"{level_ticker}:bb_pctb",
                    )
            else:
                if qual_logs is not None:
                    qual_logs.append(
                        f"BB %B trend gate: skipped (source={alert_source}, FVGREV only)"
                    )

        # All qualification gates passed
        return None

    def _find_nearest_level(
        self,
        price: float,
        levels: LevelsDict,
        level_type: str,
    ) -> Optional[NearestLevelDict]:
        """
        Find the nearest support or resistance level using dynamic classification.

        Support/resistance is determined by price position, not level name:
        - Support: levels BELOW current price
        - Resistance: levels ABOVE current price

        Args:
            price: Current price
            levels: Levels dict
            level_type: "support" or "resistance"

        Returns:
            Dict with name, price, distance, side, or None if not found
        """
        nearest: Optional[NearestLevelDict] = None
        min_distance = float("inf")

        for name, level_data in levels.items():
            if isinstance(level_data, dict):
                level_price = level_data.get("price")
            else:
                level_price = level_data
            if not level_price:
                continue

            is_below_price = level_price < price
            is_above_price = level_price > price

            if level_type == "support" and not is_below_price:
                continue
            if level_type == "resistance" and not is_above_price:
                continue

            distance = abs(price - level_price)
            if distance < min_distance:
                min_distance = distance
                nearest = {
                    "name": name,
                    "price": level_price,
                    "distance": round(distance, 2),
                    "side": "above" if price > level_price else "below",
                }

        return nearest

    def _apply_trade_gates(
        self,
        alert: ParsedTradeAlertDict,
        tags: list[str],
        ctx: TradeGatingContext,
        trace: "QualificationTrace",
        nearest_support: Optional[NearestLevelDict],
        nearest_resistance: Optional[NearestLevelDict],
    ) -> tuple[Optional[TradeAlertQualificationResult], Optional[int]]:
        """
        Apply operational trade gating checks (Stages 8-12).

        These run AFTER qualification gates. They check external conditions
        (market hours, open trades, etc.) that determine whether the trade can proceed.

        Returns:
            Tuple of (result, adjusted_quantity):
            - (result, None) if gated (skip)
            - (None, adjusted_quantity) if all gates pass (adjusted_quantity may be None for full qty)
        """
        ticker = alert.get("ticker") or ""

        def _make_result(
            action: str, skip_reason: str, trace_outcome: str
        ) -> TradeAlertQualificationResult:
            return TradeAlertQualificationResult(
                action=action,
                tags=tags,
                skip_reason=skip_reason,
                nearest_support=nearest_support,
                nearest_resistance=nearest_resistance,
                qualification_trace=trace.build(trace_outcome),
            )

        # === Stage 8: Market hours ===
        if not is_market_open(
            ticker,
            ctx.current_time,
            ctx.allow_opening_trades_during_extended_hours,
        ):
            reason = "outside_market_hours"
            trace.add_blocker("Market Hours", f"Outside market hours for {ticker}")
            return _make_result("skip", reason, "disqualified"), None

        trace.add_step("Market Hours", f"Open for {ticker}")

        # === Stage 8b: Allowed trading windows ===
        # Window enforcement is handled entirely by the subscriber (alert_subscriber.py)
        # BEFORE the qualifier is called. The subscriber routes REV outside-window as
        # exit_only, hard-disqualifies non-REV outside-window, and handles special
        # overrides (ON key level tag, quality bypass). If an alert reaches here,
        # windows are already satisfied.
        trace.add_step("Allowed Windows", "Checked by subscriber")

        # === Stage 9: Max open contracts ===
        # Overnight: margin limit applies to total contracts regardless of direction.
        # Quantity is treated as "up to" — reduced to fit available overnight slots.
        original_qty = ctx.position_quantity
        if ctx.is_overnight:
            available = ctx.max_open_contracts - ctx.open_contracts
            if available <= 0:
                reason = "exceeds_overnight_margin_reqts"
                trace.add_blocker(
                    "Overnight Margin",
                    f"{ctx.open_contracts}/{ctx.max_open_contracts} contracts already open",
                )
                return _make_result("skip", reason, "disqualified"), None
            if available < ctx.position_quantity:
                trace.add_step(
                    "Overnight Margin",
                    f"Reduced qty {ctx.position_quantity}→{available}"
                    f" ({ctx.open_contracts}/{ctx.max_open_contracts} open)",
                )
                ctx.position_quantity = available
            trace.add_step(
                "Overnight Margin",
                f"Pass: {ctx.open_contracts}+{ctx.position_quantity}/{ctx.max_open_contracts}",
            )

        # Use same-direction contracts: opposing contracts will be freed by direction_change
        # logic before the new trade opens, so they don't count against the limit.
        same_dir_contracts = ctx.open_contracts - ctx.opposing_contracts
        available_contracts = ctx.max_open_contracts - same_dir_contracts
        if available_contracts <= 0:
            reason = "max_contracts_reached"
            trace.add_blocker(
                "Max Open Contracts",
                f"{same_dir_contracts}/{ctx.max_open_contracts} same-direction contracts"
                f" ({ctx.opposing_contracts} opposing will close)",
            )
            return _make_result("skip", reason, "disqualified"), None

        # Determine adjusted quantity if we can't open the full position
        adjusted_quantity: Optional[int] = (
            ctx.position_quantity
            if ctx.is_overnight and ctx.position_quantity < original_qty
            else None
        )
        if available_contracts < ctx.position_quantity:
            adjusted_quantity = available_contracts
            trace.add_step(
                "Max Open Contracts",
                f"Pass with reduced qty: {adjusted_quantity}/{ctx.position_quantity}"
                f" ({same_dir_contracts}/{ctx.max_open_contracts} same-direction contracts"
                f", {ctx.opposing_contracts} opposing)",
            )
        else:
            trace.add_step(
                "Max Open Contracts",
                f"Pass ({same_dir_contracts}/{ctx.max_open_contracts} same-direction contracts"
                f", {ctx.opposing_contracts} opposing)",
            )

        # === Stage 11: Last entry time (RTH only) ===
        if ctx.last_entry_time_during_rth is not None:
            # Only apply during RTH — extended hours are not subject to this gate
            in_rth = is_market_open(ticker, ctx.current_time, allow_extended_hours=False)
            if in_rth:
                parts = ctx.last_entry_time_during_rth.split(":")
                last_entry = time(int(parts[0]), int(parts[1]))
                current_time_val = ctx.current_time.time()
                if current_time_val >= last_entry:
                    reason = "past_last_entry_time_during_rth"
                    trace.add_blocker(
                        "Last Entry Time (RTH)",
                        f"Past {ctx.last_entry_time_during_rth} during RTH",
                    )
                    return _make_result("skip", reason, "disqualified"), None

                trace.add_step("Last Entry Time (RTH)", f"Before {ctx.last_entry_time_during_rth}")
            else:
                trace.add_step("Last Entry Time (RTH)", "N/A (extended hours, RTH-only gate)")
        else:
            trace.add_step("Last Entry Time (RTH)", "N/A (not configured)")

        # All gates passed
        return None, adjusted_quantity
