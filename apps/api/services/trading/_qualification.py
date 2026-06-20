"""
Trade Alert Qualification - Private module for trade alert qualification

DO NOT IMPORT DIRECTLY - use TradeService public API instead.

Processes trade alerts through toggleable binary gates, then operational gates.
No scoring pipeline — just: did the indicator see a pattern? Are any gates blocking?
"""

from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import datetime, time, tzinfo
from typing import Callable, Literal, Optional, cast

from constants.market import GLOBEX_MAINTENANCE_END, PT_TZ, RTH_CLOSE_TIME
from utils.instruments import is_market_open

from domain.types import (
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


def _format_time_pt(dt: datetime) -> str:
    """Format datetime as 'HH:MM PT' for display."""
    pt_time = dt.astimezone(PT_TZ)
    return pt_time.strftime("%H:%M PT")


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

    # When set, open with fewer contracts than profile quantity (contract limit constraint)
    adjusted_quantity: Optional[int] = None

    # Qualification gate filter/diagnostic messages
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
    extended_hours_start: Literal["post_1300", "post_1500"] = "post_1300"  # gates pre-ON entries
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
        bb_pctb_series: Optional[list[tuple[datetime, float]]] = None,
        trend_ma: Optional[float] = None,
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
            level_ticker=level_ticker,
            trace=trace,
            nearest_support=nearest_support,
            nearest_resistance=nearest_resistance,
            alert_source=alert_source,
            alert_time=alert_time,
            qual_logs=qual_logs,
            bb_pctb_series=bb_pctb_series,
            current_price=current_price,
            trend_ma=trend_ma,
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
        level_ticker: str,
        trace: QualificationTrace,
        nearest_support: Optional[NearestLevelDict],
        nearest_resistance: Optional[NearestLevelDict],
        alert_source: str,
        alert_time: Optional[datetime],
        qual_logs: list[str] | None = None,
        bb_pctb_series: Optional[list[tuple[datetime, float]]] = None,
        current_price: Optional[float] = None,
        trend_ma: Optional[float] = None,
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

        # --- BB %B Trend Gate (FVGREV only) ---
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

        # --- HTF Trend Filter Gate (FVGREV only) ---
        # Block reversals fighting MNQ's higher-TF trend. trend_ma = HTF MA at
        # alert_time, computed by the caller on rollover-adjusted CONTINUOUS prices
        # (no look-ahead). UP (price > MA) blocks bearish; DOWN blocks bullish;
        # chop (|price - MA| <= chop_band) stands aside (blocks both).
        trend_cfg = gates_config.get("trend_filter") or {}
        if trend_cfg.get("enabled", False):
            if alert_source == "FVGREV":
                if trend_ma is not None and current_price is not None:
                    chop_band = trend_cfg.get("chop_band", 0.0) or 0.0
                    diff = current_price - trend_ma
                    tf_blocked = False
                    tf_reason = ""
                    if abs(diff) <= chop_band:
                        tf_reason = (
                            f"price {current_price:.2f} within +/-{chop_band:.1f} of "
                            f"HTF MA {trend_ma:.2f} (chop), stand aside"
                        )
                        tf_blocked = True
                    elif direction == "bearish" and diff > 0:
                        tf_reason = (
                            f"price {current_price:.2f} > HTF MA {trend_ma:.2f} "
                            f"(uptrend), blocks bearish FVGREV"
                        )
                        tf_blocked = True
                    elif direction == "bullish" and diff < 0:
                        tf_reason = (
                            f"price {current_price:.2f} < HTF MA {trend_ma:.2f} "
                            f"(downtrend), blocks bullish FVGREV"
                        )
                        tf_blocked = True

                    if tf_blocked:
                        tags.append("gate:trend_filter:blocked")
                        trace.add_blocker(
                            "HTF Trend Filter",
                            tf_reason,
                            against=f"{level_ticker}:htf_ma",
                        )
                        if qual_logs is not None:
                            qual_logs.append(f"HTF trend filter: BLOCKED - {tf_reason}")
                        return _make_blocked(f"trend_filter:{tf_reason}")

                    trace.add_step(
                        "HTF Trend Filter",
                        f"Pass (price={current_price:.2f}, MA={trend_ma:.2f})",
                        against=f"{level_ticker}:htf_ma",
                    )
                else:
                    trace.add_step(
                        "HTF Trend Filter",
                        "Pass (no HTF MA data)",
                        against=f"{level_ticker}:htf_ma",
                    )
            else:
                if qual_logs is not None:
                    qual_logs.append(
                        f"HTF trend filter: skipped (source={alert_source}, FVGREV only)"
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

        # === Stage 8a: Extended-hours start window ===
        # When ext-hours opening is on AND the user picked "post_1500", block
        # entries during 13:00-15:00 PT (RTH close → ON open). Orthogonal to
        # close_trades_before_on_session, which manages existing positions in
        # the same window — this only gates *new* entries.
        if (
            ctx.allow_opening_trades_during_extended_hours
            and ctx.extended_hours_start == "post_1500"
        ):
            current_time_pt = ctx.current_time.astimezone(PT_TZ).time()
            if RTH_CLOSE_TIME <= current_time_pt < GLOBEX_MAINTENANCE_END:
                reason = "extended_hours_pre_on_skipped"
                trace.add_blocker(
                    "Extended Hours Start",
                    f"Profile set to post_1500; blocked {_format_time_pt(ctx.current_time)} "
                    f"(13:00-15:00 PT pre-ON window)",
                )
                return _make_result("skip", reason, "disqualified"), None
            trace.add_step("Extended Hours Start", "post_1500: outside pre-ON window")

        # === Stage 8b: Allowed trading windows ===
        # Window enforcement is handled entirely by the subscriber
        # (alert_subscriber.py) BEFORE the qualifier is called. If an alert
        # reaches here, windows are already satisfied.
        trace.add_step("Allowed Windows", "Checked by subscriber")

        # === Stage 9: Max open contracts ===
        # ONE mechanism for RTH and overnight. The only differences are the cap
        # (ctx.max_open_contracts, pre-resolved to the RTH-or-overnight limit by
        # the caller) and the skip-reason label. Opposing contracts are FREED by
        # the direction-change close-then-open before the new trade opens (and the
        # entry waits for IBKR flat — see _await_ibkr_flat_for_direction_change),
        # so only SAME-direction contracts count against the cap. A net-neutral
        # reversal (close N opposing → open N) therefore never exceeds the cap,
        # overnight included. ctx.opposing_contracts is already restricted to the
        # contracts this opener is ALLOWED to close (the close-matrix; see
        # _build_gating_context) — un-closeable / manual opposing are NOT credited.
        same_dir_contracts = ctx.open_contracts - ctx.opposing_contracts
        available_contracts = ctx.max_open_contracts - same_dir_contracts
        if available_contracts <= 0:
            reason = (
                "exceeds_overnight_margin_reqts" if ctx.is_overnight else "max_contracts_reached"
            )
            trace.add_blocker(
                "Max Open Contracts",
                f"{same_dir_contracts}/{ctx.max_open_contracts} same-direction contracts"
                f" ({ctx.opposing_contracts} opposing freed)",
            )
            return _make_result("skip", reason, "disqualified"), None

        # Determine adjusted quantity if we can't open the full position ("up to").
        adjusted_quantity: Optional[int] = None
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
