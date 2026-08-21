"""
TypedDict definitions for internal data structures.

These provide static type checking without runtime validation overhead.
Use Pydantic (in schemas/) for data crossing system boundaries.

TypedDicts are used for:
- Database rows returned from repositories
- Internal data transformations
- Function parameters that accept structured dicts

Naming conventions:
- *Row: Raw database row (matches DB column names)
- *Dict: Transformed data for internal use
- *Input: Data for creating/updating records
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from typing import (
    TYPE_CHECKING,
    Literal,
    NotRequired,
    Optional,
    Protocol,
    TypedDict,
    Union,
)

if TYPE_CHECKING:
    from context.time import TimeContext
    from repositories.trades import TradeRepository
from uuid import UUID

import pytz


# =============================================================================
# JSON-compatible type alias
# =============================================================================

# JsonValue represents any JSON-compatible Python value
JsonValue = Union[str, int, float, bool, None, list["JsonValue"], dict[str, "JsonValue"]]


# =============================================================================
# External Service Protocols
# =============================================================================


class TradingEngineProtocol(Protocol):
    """Protocol for trading engine interface used by price monitoring and backtesting."""

    # Properties for market timing and data access
    tz: pytz.BaseTzInfo
    market_open: time
    market_close: time
    trade_repo: "TradeRepository"

    # Methods for trade management
    async def trigger_pending_orders(
        self, ticker: str, current_price: float, time_context: Optional["TimeContext"] = None
    ) -> list["TradeRow"]: ...
    async def check_open_trades(
        self,
        ticker: str,
        price: float,
        time_context: Optional["TimeContext"] = None,
        close_trades_before_on_session: bool = True,
        go_flat_friday: bool = True,
        daily_loss_limit: Optional[float] = None,
        backtest_run_id: Optional[UUID] = None,
        max_open_contracts_overnight: Optional[int] = None,
    ) -> list["TradeRow"]: ...
    async def check_live_orders(self, ticker: str) -> list["TradeRow"]: ...

    # Methods for backtest safety net (force-close leaked trades between days)
    async def get_open_trades_by_run_id(self, run_id: UUID) -> list["TradeRowWithContext"]: ...
    async def close_trade(
        self,
        trade_id: UUID,
        exit_price: float,
        reason: str,
        closed_at: Optional[datetime] = None,
        time_context: Optional["TimeContext"] = None,
    ) -> Optional["TradeRow"]: ...


# =============================================================================
# Trade-related TypedDicts
# =============================================================================


class OrderStatusDict(TypedDict):
    """IBKR order status returned by IBKRClient.get_order_status()."""

    status: str  # e.g. "Submitted", "Filled", "Cancelled"
    filled: float  # ib_async returns float for contract counts
    remaining: float
    avgFillPrice: float


class BrokerPositionDict(TypedDict):
    """IBKR position returned by IBKRClient.get_positions()."""

    ticker: str  # Keryx ticker (e.g., "MES")
    quantity: int  # Net position (positive=long, negative=short)
    avg_cost: float  # Average cost per contract
    unrealized_pnl: float  # Unrealized P&L from IBKR portfolio


class BrokerOpenOrderDict(TypedDict):
    """IBKR currently-live order returned by IBKRClient.get_open_orders()."""

    order_id: int
    client_id: NotRequired[Optional[int]]  # IBKR API client (Keryx=1, manual=0)
    status: str  # "Submitted", "PreSubmitted", "PendingSubmit", etc.
    action: str  # "BUY" or "SELL"
    quantity: float
    ticker: str  # Keryx ticker
    contract_ticker: str  # Resolved contract (e.g., "MNQM6")
    order_type: str  # "MKT", "LMT", "STP"
    limit_price: Optional[float]
    aux_price: Optional[float]  # Stop price for STP orders
    outside_rth: NotRequired[bool]  # True if order is eligible to fill outside RTH


class BracketTPSlot(TypedDict):
    """Input slot for one TP leg when building a per-bracket native order."""

    price: float
    quantity: int
    level: str
    tp_rank: int  # 1 or 2 (1-based)


class BracketRow(TypedDict, total=False):
    """A row from `keryx_brackets` — one IBKR native bracket per Keryx trade-slot.

    Each row represents (parent + SL + TP) for one TP slot of one trade.
    initial_quantity = sum of bracket quantities. parent qty == sl qty == tp qty
    within a bracket.

    Per-bracket lifecycle state is derived from keryx_orders +
    ibkr_orders joins (not stored on the row).
    """

    id: UUID
    trade_id: UUID
    tp_rank: int  # 1 or 2 (1-based)
    quantity: int
    ibkr_entry_order_id: Optional[int]
    ibkr_stop_order_id: Optional[int]
    ibkr_tp_order_id: Optional[int]
    entry_abandoned_at: Optional[datetime]  # set when a dead-unfilled entry's qty was dropped
    created_at: datetime
    updated_at: datetime


class NativeBracketResult(TypedDict):
    """Return shape from IBKRClient.place_native_bracket.

    A native IBKR bracket: parent (entry) + SL child + TP child, glued by
    parentId chain. transmit=True only on the TP so all three submit as a
    single batch. IBKR's bracket primitive auto-cancels the sibling on
    fill — Keryx-side cleanup is unnecessary on that path.

    On partial-placement failure, already-placed legs are cancelled before
    returning ok=False, so a False result implies no live orders at IBKR
    for this bracket.
    """

    ok: bool
    ibkr_entry_order_id: Optional[int]
    ibkr_stop_order_id: Optional[int]
    ibkr_tp_order_id: Optional[int]
    error: Optional[str]


class TradeRow(TypedDict, total=False):
    """Raw database row from trades table.

    Status is the single canonical lifecycle column with six values:
    'pending_approval', 'pending', 'open', 'closing', 'closed', 'cancelled'.
    Per-bracket transient states are derived from
    keryx_orders.pending_since (modifying) / ibkr_errors (degraded);
    emergency close substate is recorded on trade_exits.exit_reason.
    """

    # Required fields
    id: UUID
    opened_at: datetime
    ticker: str
    direction: str  # "long" or "short"
    entry_price: Decimal
    trading_account: str

    # Optional/nullable fields
    closed_at: Optional[datetime]
    exit_price: Optional[Decimal]
    pnl_points: Optional[Decimal]
    status: str  # see docstring for canonical values
    tighter_stop_triggered: bool
    max_drawdown_pts: Decimal
    peak_pnl_pts: Decimal
    trade_alert_qualification_id: Optional[UUID]
    manual: bool
    backtest_run_id: Optional[UUID]
    exit_settings: Optional[JsonValue]
    contract_ticker: Optional[str]
    # Scale-out
    remaining_quantity: int
    initial_quantity: int
    # Surfaced from keryx_orders.intended_price (entry leg) by repository
    # LATERAL joins or set in-memory before event publish — not a trades column.
    limit_price: Optional[Decimal]


class TradeRowWithContext(TradeRow):
    """Trade row with JOINed qualification and alert context.

    Most repository queries LEFT JOIN trade_alert_qualifications and trade_alerts
    to include these fields. Use this type for those query results.
    """

    qualification_details: Optional[JsonValue]
    qualification_trace: Optional[JsonValue]
    alert_source: Optional[str]
    tv_alert_message: Optional[str]
    alert_metadata: Optional[JsonValue]  # trade_alerts.metadata (FVG* trailing JSON)


class TradePnlRow(TypedDict):
    """Partial trade row for P&L aggregation queries."""

    pnl_points: Optional[Decimal]
    ticker: str
    initial_quantity: int


class PendingOrderSummaryDict(TypedDict):
    """Partial trade row for pending limit orders summary.

    limit_price is sourced from keryx_orders.intended_price WHERE
    order_role='entry' (joined in the repository query — not a trades column).
    """

    id: UUID
    direction: str
    limit_price: Optional[Decimal]


class TradeExitRow(TypedDict):
    """Raw database row from trade_exits table (partial exits)."""

    id: UUID
    trade_id: UUID
    exit_sequence: int
    quantity: int
    exit_price: Decimal
    exit_reason: str
    pnl_points: Decimal
    closed_at: datetime
    created_at: datetime
    level_tvid: NotRequired[str | None]
    closed_by_ref: NotRequired[str | None]


class PartialExitDict(TypedDict):
    """Transformed partial exit for API response."""

    sequence: int
    quantity: int
    exit_price: float
    exit_reason: str
    points: float
    pnl_dollars: float
    closed_at: str  # ISO format
    level_tvid: NotRequired[str | None]
    closed_by_ref: NotRequired[str | None]


class PartialExitFieldsDict(TypedDict, total=False):
    """Partial exit fields added to trade responses."""

    initial_quantity: int
    remaining_quantity: int
    partial_exits: list["PartialExitDict"]
    realized_pnl_dollars: float


class TradeCreateInput(TypedDict, total=False):
    """Input data for creating a new trade.

    quantity here is the size-at-creation; the repository writes it to
    initial_quantity and remaining_quantity. limit_price is plumbed
    through to the keryx_orders entry leg by the repository (not
    stored on the trades row).
    """

    ticker: str
    direction: str
    entry_price: Decimal
    trading_account: Optional[str]  # Optional for pending trades
    quantity: int
    manual: bool
    limit_price: Optional[Decimal]
    exit_settings: Optional[JsonValue]
    trade_alert_qualification_id: Optional[UUID]
    backtest_run_id: Optional[UUID]
    opened_at: Optional[datetime]  # For backtests
    alert_source: Optional[str]  # Source (REV, FVGREV, etc.) — not a DB column, for cache only
    contract_ticker: Optional[str]  # IBKR resolved contract (e.g., "MNQM6")
    # 'pending' (default) is correct for the live broker path so
    # BracketController.submit_bracket's precondition admits the row and
    # on_entry_fill promotes 'pending' → 'open' on confirmed fill. 'open' is
    # for paths with no broker (backtest, paper without IBKR) where there is
    # no fill callback to drive the promotion.
    status: Literal["pending", "open"]


class TradeCloseInput(TypedDict, total=False):
    """Input data for closing a trade."""

    exit_price: Decimal
    pnl_points: Decimal
    closed_at: Optional[datetime]  # For backtests
    max_drawdown_pts: Decimal  # Optional - updated on close
    peak_pnl_pts: Decimal  # Optional - updated on close


class TradeUpdateInput(TypedDict, total=False):
    """Input data for updating trade fields."""

    tighter_stop_triggered: bool
    max_drawdown_pts: Decimal
    peak_pnl_pts: Decimal
    status: str


class PendingTradeUpdateInput(TypedDict, total=False):
    """Input data for updating pending trade fields."""

    direction: Optional[str]
    limit_price: Optional[Decimal]
    entry_price: Optional[Decimal]
    price_stop_loss: Optional[Decimal]
    price_profit_target: Optional[Decimal]
    quantity: Optional[int]
    targets: Optional[list["TargetDict"]]


class TradeActionResultDict(TypedDict, total=False):
    """
    Result of a trade action (open, skip, pending, etc.).

    This is a polymorphic type - different fields are present depending on action.
    The action field determines which other fields are present.
    """

    # Always present
    action: str  # "opened", "skip", "disabled", "pending", "requires_confirmation"

    # Present for most actions
    alert_id: Optional[str]
    trade_alert_qualification_id: Optional[str]

    # Present when trade created
    trade_id: Optional[str]
    trade: Optional["TradeRow"]

    # Present for skip/requires_confirmation
    reason: Optional[str]
    qualification_tags: Optional[list[str]]
    qualification: Optional[JsonValue]

    # Present for pending_limit (FVGREV fib retracement)
    retracement_level: Optional[float]

    # Present for requires_confirmation
    alert: Optional["ParsedTradeAlertDict"]


class PriceUpdateResultDict(TypedDict):
    """Result of processing a price update through the price processor."""

    ticker: str
    price: float
    source: str
    stored: bool
    broadcast: bool


# =============================================================================
# Trade Alert TypedDicts
# =============================================================================


class TradeAlertMetadataDict(TypedDict, total=False):
    """Metadata for trade alerts (REV, FVGREV, FVGMO)."""

    # REV new format (alert candle OHLC)
    confidence: float  # Confidence score from indicator
    alert_candle_open: float  # Alert candle open
    alert_candle_high: float  # Alert candle high
    alert_candle_low: float  # Alert candle low
    alert_candle_close: float  # Alert candle close

    confirm_time: str  # HH:MM in PT (FVGREV, e.g. "09:45") or ISO datetime (REV legacy)
    # Alert-origin zone bounds (now in the FVGREV/FVGCBO trailing JSON).
    # Read by the zone-anchored SL mode.
    zone_low: float
    zone_high: float
    # FVGREV source TF: "15m"/"30m"/"1H"/"4H". Lets us compare backtest
    # performance across runs at different htfInput values.
    source_tf: str
    # FVGREV chart TF: the TradingView chart resolution the indicator was
    # running on (e.g. "1m" live, "5m" backfill). Lets us distinguish live
    # alerts from backfilled ones at the same source_tf.
    chart_tf: str
    # TVID for chart-to-Keryx correlation
    tvid: str  # 6-digit zero-padded ID from TradingView indicator
    # FVGREV zone age at confirm: minutes from the gap's first-seen formation
    # (impulse) to this confirm. -1 when the indicator couldn't resolve formTime.
    # Lets backtests bucket trade outcome by how mature the zone was when it fired.
    zone_age_min: int

    # FVGREV/FVGCBO trailing-JSON enrichment (fvg.pine f_rev_json / f_cbo_json).
    # Gate INPUTS (nearest_opp_*, zone_dist, lrc_*, slope_deg, …) stay sweepable by
    # Keryx; `gated`/`gate_reason` are the indicator's own gate verdict (the on-chart
    # yellow triangle). TradeOpeningSubscriber.handle acts on `gated` (source-agnostic):
    # live → approval-required (operator may override); backtest → skipped when
    # management.disallow_gated_trade_alerts is on (default), else opened so the cohort
    # can be A/B'd. All optional (pre-JSON payloads omit them).
    gated: bool  # indicator would have blocked this confirm (→ approval-required / skip)
    gate_reason: str  # FVGREV: blocking gate(s): opp_zone / lrc_opp_band / zone_dist
    was_ec: bool  # FVGREV: reversal was early-confirm-seeded (the EC discriminator)
    extreme: float  # FVGREV: zone penetration / MAE proxy (recovered p[4])
    zone_dist: float  # confirm vs engaged-zone near edge (FVGREV) / breakout context
    nearest_same_dist: float  # distance to nearest same-direction zone at confirm
    nearest_opp_dist: float  # distance to nearest opposing zone in the path (opp-zone gate)
    nearest_opp_depth: float  # height of that opposing zone (opp-zone gate)
    slope_deg: float  # FVGREV: 8-EMA slope (deg) at confirm — trend context
    confirm_rel_vol: float  # FVGREV: confirm-bar volume / rolling baseline
    # FVGCBO compression/breakout structural inputs (the near zone edge for the
    # structural stop is derivable: dir==long ? zone_high : zone_low).
    b1_body_ratio: float  # coil mean body / ATR — compression gate input
    b1_range_ratio: float  # coil range / ATR — compression gate input
    break_atr: float  # close past coil edge in ATR — breakout freshness gate input
    atr14: float  # 14-bar ATR at trigger
    coil_high: float  # coil (b1) high
    coil_low: float  # coil (b1) low
    b1_mid: float  # coil (b1) midpoint
    ema8: float  # 8-EMA at trigger — trend reference
    brk_rel_vol: float  # breakout (b0) bar volume / rolling baseline
    coil_rel_vol: float  # mean coil (b1) volume / rolling baseline

    # noteworthy-candles.pine NWC ("noteworthy candle") fields
    subtype: str  # formation machine code (e.g. "engulf", "pwr", "u5")
    label: str  # spoken phrase for TTS (e.g. "engulfing", "5 minute U-Turn")

    # HEARTBEAT field — stable per-indicator identifier (e.g. PB_NOTEWORTHY_CANDLES)
    indicator_name: str

    # LRCTAG fields — linear-regression-channel σ-band tag (informational)
    side: str  # "upper" | "lower" — which σ band was tagged
    trigger_mult: float  # σ multiplier that fired (with- or against-trend)
    close_price: float  # Close at fire time (price field carries the trigger band)
    slope_dir: str  # "bull" | "bear" | "flat" — current channel slope sign
    trend_strength: float  # slope / dev — normalized trend strength
    midline: float  # Channel midline (linreg intercept extended to current bar)
    dev: float  # 1-σ deviation of the channel
    chan_top: float  # Channel top boundary (mid + dev*devlen)
    chan_bottom: float  # Channel bottom boundary (mid - dev*devlen)

    # WYCKSWP fields — wyckoff-spring-upthrust.pine spring/upthrust reversals
    # (companion notification source, TTS + push only — never opens a trade).
    tf: str  # detecting timeframe "5"/"15"/"30"/"60"/"240" — drives push priority
    push: bool  # indicator asked for a push (TF crossed the source's push threshold — NWC ≥15m, WYCKSWP ≥1H)
    level: float  # swept range edge (support for springs, resistance for upthrusts)
    terminal: bool  # True for the violent Terminal Shakeout / Upthrust variant

    # QM fields — quasimodo.pine over-and-under reversals (companion notification
    # source, TTS + push only). Shares tf/level/subtype above; level = the
    # left-shoulder QM level. trigger is stored for analysis, not surfaced.
    # TRC reuses `trigger` with "initial" (regime flip) | "re-entry" (emergence
    # re-entry into the active bias) — QM and TRC never co-occur on one alert.
    trigger: str  # QM: "break"|"retrace" — TRC: "initial"|"re-entry"

    # ADZX fields — PB Weighted AD zero-line cross (informational, TTS-only).
    line: str  # "weighted" | "unweighted" | "both" — which AD line(s) crossed
    weighted_ad: float  # weighted (histogram) AD value at the cross
    unweighted_ad: float  # unweighted (blue line) AD value at the cross

    # RBALIGN fields — range-bias.pine aligned entry-TF flip (advisory notification,
    # never stored). `tf` above carries the RBFLIP flip TF; these carry RBALIGN's
    # range/entry pair and retrace depth for the spoken phrase.
    htf: str  # HTF range TF the entry flip aligned into: "240"/"120"/"60"/"30"
    entry_tf: str  # entry-flip TF: "15"/"10"/"5"/"3"
    depth: str  # retrace depth as integer % into the range
    # RBFLIP dedup: the paired HTF range ("30"/"60"/"240") a flip aligned INTO this bar,
    # present only when the flip also fired an RBALIGN. _handle_range_bias_flip suppresses the
    # flip notification when this HTF's aligned-entry notification will be delivered.
    align_htf: str

    # PDVATAG / ONVATAG value-area tags reuse `side` above ("vah" | "val").

    # HTF mean-reversion — synthetic-zone geometry from a confirmed LRCTAG /
    # HTFPVTSWP `rev` payload (parsed in services/alerts/_parser.py). Present
    # only on confirmed reversal trade alerts; its presence is the discriminator
    # the qualifier uses to route a confirmed reversal (vs the raw tag/sweep).
    htf_mean_reversion: "HTFMeanReversionMetadataDict"


class HTFMeanReversionMetadataDict(TypedDict, total=False):
    """`metadata.htfmr` payload — synthetic-zone geometry for a trade derived
    from a confirmed LRCTAG/HTFPVTSWP reversal alert.

    As of the Pine-confirmation cutover, the indicator confirms the reversal
    in-Pine and emits the geometry (near/far edges, extreme) in the payload
    (`services/alerts/_parser.py:_parse_confirmed_reversal`). Keryx resolves
    the bracket at open time: SL = far_edge ∓ sl_pad and TP1/TP2 from the
    per-source profile config (`alert_subscriber`), so the sizing fields below
    are no longer carried in the payload — they're computed downstream."""

    origin_source: str  # "LRCTAG" | "HTFPVTSWP"
    confirmed_reversal: bool  # True for the in-Pine EMA-2/2 confirmed payload
    alert_price: float  # confirm-bar close (entry reference)
    extreme: float  # tracked extreme through the reversal (stop-ref display)
    confirm_time: str  # confirm-bar timestamp from the indicator
    side: str  # "upper" | "lower"
    slope_dir: Optional[str]  # LRCTAG slope sign; absent for HTFPVTSWP
    swept_price: float  # HTFPVTSWP only — the swept HTF pivot price
    near_edge: float
    far_edge: float
    chart_tf: str  # raw timeframe.period of the confirming chart (e.g. "1")
    tvid: str  # 6-digit TradingView alert id, when present


class ParsedTradeAlertDict(TypedDict, total=False):
    """
    Parsed trade alert from TradingView message.

    Output of parse_trade_alert(). Some fields may be None if parsing
    fails to extract them from the message.

    Note: When alerts are stored and retrieved from DB, additional fields
    like timestamp may be present.
    """

    # Always present (set by parser)
    type: str  # Always "trade_alert"
    message: str  # Original message

    # Extracted fields (may be None if not parseable)
    ticker: Optional[str]
    direction: Optional[str]  # "bullish" or "bearish"
    pattern_type: Optional[str]
    price: Optional[Union[float, Decimal]]  # Can be float from parser or Decimal from DB
    timeframe: Optional[str]
    source: Optional[str]  # "REV", "MAC", "ORB", "FVGREV", etc.
    icons: Optional[str]  # Display icons for the alert
    metadata: Optional[
        TradeAlertMetadataDict
    ]  # Alert metadata (REV: alert candle OHLC, FVGREV: zone data)

    # TVID columns (populated at ingestion, stored in DB)
    alert_tvid: Optional[str]  # 6-digit TradingView alert ID
    zone_tvid: Optional[str]  # 6-digit zone TVID (FVGREV only)

    # Added when alert is stored/retrieved from DB
    timestamp: Optional[str]  # ISO format timestamp string


class ParsedContextAlertDict(TypedDict, total=False):
    """
    Parsed context alert from TradingView message.

    Output of parse_context_alert(). Context alerts provide market data
    (levels, zones, conditions) rather than trade alerts.
    """

    type: str  # "level", "zone", "condition", "gap"
    ticker: Optional[str]
    timeframe: Optional[str]
    source: Optional[str]

    # Level-specific
    level_type: Optional[str]
    level_name: Optional[str]
    price: Optional[float]

    # Zone-specific
    zone_type: Optional[str]
    high: Optional[float]
    low: Optional[float]

    # Condition-specific
    condition_type: Optional[str]
    value: Optional[str]

    # Gap-specific
    gap_type: Optional[str]
    gap_size: Optional[float]


# =============================================================================
# Parsed Context Alert TypedDicts (output of _parser.py functions)
# =============================================================================


class LevelPriceEntryDict(TypedDict):
    """Single level entry in parsed levels alert (e.g., from KDL/MPL)."""

    price: float
    display_name: Optional[str]


class ParsedLevelsAlertDict(TypedDict, total=False):
    """
    Output of _parse_level_alert() for KDL/MPL alerts.

    Contains batch key:value levels from TradingView indicators.
    type is always "levels".
    """

    type: str  # "levels"
    alert_type: str  # e.g., "static"
    ticker: str
    current_price: Optional[float]
    levels: dict[str, LevelPriceEntryDict]
    gap: "GapMetadataDict"  # Optional gap data from KDL alerts
    source: str  # "KDL", "VPL"
    chart_tf: str  # chart timeframe, self-reported via the `tf:` key. Absent on old payloads.


class ParsedZoneAlertDict(TypedDict):
    """
    Output of _parse_fvg_alert() for FVG alerts.

    Contains a single FVG zone. type is always "zone".
    """

    type: str  # "zone"
    zone_type: str  # "bull_fvg" or "bear_fvg"
    ticker: str
    top_price: float
    bottom_price: float
    source: str  # "FVGNEW" or "FVGFILL"


class ParsedZoneNewAlertDict(TypedDict):
    """
    Output of _parse_fvg_new_alert() and _parse_sr_zone_alert().

    Notification that a new zone was confirmed. type is always "zone_new".
    """

    type: str  # "zone_new"
    ticker: str
    zone_type: str  # "demand", "supply", "support", or "resistance"
    top_price: float
    bottom_price: float
    source: str  # "FVGNEW", "SUP", or "RES"
    tvid: NotRequired[str]  # 6-digit TVID for chart correlation
    chart_tf: NotRequired[str]  # chart timeframe the alert fired on (liveness)


class ParsedZoneFillAlertDict(TypedDict):
    """
    Output of _parse_fvg_fill_alert() and _parse_sr_zone_fill_alert().

    Notification that a zone was filled/invalidated. type is always "zone_fill".
    """

    type: str  # "zone_fill"
    ticker: str
    zone_type: str  # "demand", "supply", "support", or "resistance"
    direction: str  # "demand", "supply", "support", or "resistance"
    top_price: float
    bottom_price: float
    source: str  # "FVGFILL", "SUPFILL", or "RESFILL"
    tvid: NotRequired[str]  # 6-digit TVID for chart correlation
    chart_tf: NotRequired[str]  # chart timeframe the alert fired on (liveness)


class ParsedSingleLevelAlertDict(TypedDict):
    """
    Output of _parse_ma_alert() and _parse_2dvw_alert().

    Contains a single level from MA/VWAP indicators. type is always "level".
    (RVW is now batched — see _parse_level_alert + _add_vwap_mirror_bands.)
    """

    type: str  # "level"
    level_type: str  # "ma" or "vwap"
    ticker: str
    name: str  # e.g., "5m8EMA", "rvw_d"
    display_name: str  # e.g., "5m 8 EMA", "Daily VWAP"
    price: float
    source: str  # "MA", "RVW", "2DVW"


class ParsedPriceAlertDict(TypedDict):
    """
    Output of _parse_price_alert() for PRICE alerts.

    Price updates for trade management. type is always "price".
    """

    type: str  # "price"
    ticker: str
    timeframe: str  # e.g., "1m", "5m"
    price: float
    source: str  # "PRICE"


class ParsedDirectionalAlertDict(TypedDict):
    """
    Output of _parse_directional_alert() for RSIDIR / TRCDIR alerts.

    Directional overlay state for the confluence engine — not a level. type is
    always "directional"; direction is bull/bear/none.
    """

    type: str  # "directional"
    ticker: str
    source: str  # "RSIDIR" | "TRCDIR"
    direction: str  # "bull" | "bear" | "none"
    timeframe: str | None


# Union of all possible context alert return types
ParsedContextAlertResult = Union[
    ParsedLevelsAlertDict,
    ParsedZoneAlertDict,
    ParsedZoneNewAlertDict,
    ParsedZoneFillAlertDict,
    ParsedSingleLevelAlertDict,
    ParsedPriceAlertDict,
    ParsedDirectionalAlertDict,
]


class DirectionalStateRow(TypedDict):
    """Raw database row from the directional_states table."""

    ticker: str
    source: str
    direction: str
    timeframe: str | None
    created_at: datetime


class TradeAlertRow(TypedDict, total=False):
    """Raw database row from trade_alerts table."""

    id: UUID
    created_at: datetime
    ticker: str
    source: str  # "REV", "MAC", "ORB", "FVGREV", etc.
    bias: str  # "bullish" or "bearish"
    price: Decimal
    tv_alert_message: str
    icons: Optional[str]
    metadata: Optional[
        TradeAlertMetadataDict
    ]  # Alert metadata (REV: alert candle OHLC, FVGREV: zone data)


class TradeAlertQualificationRow(TypedDict, total=False):
    """Raw database row from trade_alert_qualifications table."""

    id: UUID
    trade_alert_id: UUID
    qualification_details: Optional[JsonValue]
    created_at: datetime
    qualification_trace: Optional[JsonValue]
    backtest_run_id: Optional[UUID]
    trade_skip_reason: Optional[str]


class TradeAlertWithQualification(TypedDict, total=False):
    """Trade alert joined with its qualification data (from get_trade_alerts)."""

    # From trade_alerts
    id: UUID
    timestamp: datetime  # Aliased from created_at
    ticker: str
    source: str
    bias: str  # "bullish" or "bearish"
    price: Decimal
    tv_alert_message: str
    icons: Optional[str]
    alert_tvid: Optional[str]  # 6-digit TradingView alert ID
    metadata: Optional[
        TradeAlertMetadataDict
    ]  # Alert metadata (REV: alert candle OHLC, FVGREV: zone data)

    # From trade_alert_qualifications (joined)
    trade_alert_qualification_id: Optional[UUID]  # Aliased from eq.id
    qualification_details: Optional[JsonValue]
    qualification_trace: Optional[JsonValue]
    trade_skip_reason: Optional[str]
    backtest_run_id: Optional[UUID]

    # Computed fields (EXISTS checks)
    traded: bool
    pending_approval: bool
    pending_entry: bool
    cancelled: bool


class TradeAlertForBacktest(TypedDict, total=False):
    """Trade alert data for backtesting (from get_trade_alerts_for_backtest)."""

    id: UUID
    ticker: str
    bias: str  # "bullish" or "bearish"
    price: Decimal
    source: str
    tv_alert_message: str
    timestamp: datetime  # Aliased from created_at
    metadata: dict[str, object] | None


class LevelAlertRow(TypedDict, total=False):
    """Raw database row from level_alerts table."""

    id: UUID
    timestamp: datetime  # Aliased from created_at
    ticker: str
    source: str
    level_name: str
    level_price: Decimal
    current_price: Decimal
    distance: Decimal
    proximity_type: str
    tv_alert_message: str
    icons: Optional[str]


class QualificationStatsDict(TypedDict):
    """Qualification statistics for a day or backtest run."""

    alerts_total: int
    alerts_traded: int
    alerts_skipped: int


class TradeAlertGroupedRow(TypedDict):
    """Trade alert count grouped by ticker and source."""

    ticker: str
    source: str
    count: int


# =============================================================================
# Level TypedDicts
# =============================================================================


class LevelRow(TypedDict):
    """Raw database row from levels table."""

    id: int
    created_at: datetime
    ticker: str
    name: str
    price: Decimal
    source: Optional[str]
    display_name: Optional[str]
    tv_alert_message: Optional[str]


class LevelDict(TypedDict, total=False):
    """Level data for API responses (may include computed fields)."""

    id: int
    ticker: str
    name: str
    price: float  # Converted from Decimal
    source: Optional[str]
    display_name: Optional[str]
    icons: Optional[str]  # Computed based on level type


class LevelSummaryRow(TypedDict):
    """Partial level row for summary queries (get_current_levels)."""

    name: str
    display_name: Optional[str]
    price: Decimal
    source: Optional[str]
    timestamp: datetime  # Aliased from created_at


class LevelNearPriceRow(TypedDict):
    """Level with distance from a reference price."""

    name: str
    display_name: Optional[str]
    price: Decimal
    source: Optional[str]
    timestamp: datetime
    distance: Decimal


class LevelAtTimeRow(TypedDict, total=False):
    """Partial level row for time-based queries."""

    name: str
    price: Decimal
    display_name: Optional[str]
    source: str
    created_at: datetime


class LevelLookupDict(TypedDict):
    """Level data in dict-keyed format for lookups."""

    price: float
    display_name: str
    created_at: datetime
    ticker: str


class EnrichedLevelDict(LevelLookupDict, total=False):
    """Level with optional FVG zone metadata from inject_fvg_boundaries."""

    fvg_zone_health: float
    fvg_zone_depth: float
    fvg_zone_dir: str
    fvg_edge: str
    fvg_tvid: str  # 6-digit TVID from the zone's TradingView alert


# =============================================================================
# Zone TypedDicts
# =============================================================================


class ZoneRow(TypedDict):
    """Raw database row from zones table."""

    id: UUID
    created_at: datetime
    ticker: str
    zone_type: str
    high_price: Decimal
    low_price: Decimal
    source: Optional[str]
    name: Optional[str]


class ZoneSummaryRow(TypedDict):
    """Partial zone row for summary queries."""

    zone_type: str
    direction: str
    top: Decimal
    bottom: Decimal
    timestamp: datetime
    source: str
    health: NotRequired[Decimal]
    tvid: NotRequired[str | None]


class ZoneAtTimeRow(TypedDict):
    """Partial zone row for time-based queries."""

    name: str
    top: Decimal
    bottom: Decimal
    health: float
    created_at: datetime


# =============================================================================
# Gap TypedDicts
# =============================================================================


class GapRow(TypedDict, total=False):
    """Raw database row from gaps table."""

    id: UUID
    ticker: str
    distance: Decimal
    direction: str  # "up" or "down"
    fill_price: Decimal
    created_at: datetime
    filled_at: Optional[datetime]
    tv_alert_message: Optional[str]


# =============================================================================
# Condition TypedDicts
# =============================================================================


class ConditionRow(TypedDict, total=False):
    """Raw database row from conditions table."""

    id: UUID
    ticker: str
    created_at: datetime
    opinion_score: Decimal
    overextension: Optional[Decimal]
    momentum_state: Optional[str]  # "BullAccel", "BullDecel", "BearAccel", "BearDecel"
    volatility_percentile: Optional[int]
    price_deviation: Optional[Decimal]
    volume_surge: bool
    price_structure: Optional[str]
    time_multiplier: Optional[Decimal]
    session_progress: Optional[int]
    source: Optional[str]
    tv_alert_message: Optional[str]
    adx: Optional[Decimal]
    adx_exhausted: Optional[bool]
    choppiness: Optional[Decimal]
    bull_conviction_fading: Optional[bool]
    bear_conviction_fading: Optional[bool]


# =============================================================================
# Trade Log TypedDicts
# =============================================================================


class TradeLogRow(TypedDict, total=False):
    """Raw database row from trade_logs table."""

    id: UUID
    trade_id: UUID
    log: str
    context_time_at: datetime
    created_at: Optional[datetime]


class IbkrExecutionRow(TypedDict, total=False):
    """Raw database row from ibkr_executions table."""

    id: UUID
    keryx_trade_id: Optional[UUID]
    ibkr_exec_id: str
    ibkr_order_id: int
    ibkr_perm_id: int
    acct_number: str
    ticker: str
    side: str
    quantity: Decimal
    price: Decimal
    avg_price: Decimal
    cum_qty: Decimal
    exchange: str
    order_ref: Optional[str]
    client_id: Optional[int]
    commission: Optional[Decimal]
    commission_currency: Optional[str]
    realized_pnl: Optional[Decimal]
    executed_at: datetime
    created_at: Optional[datetime]


class MissingBrokerPnlRow(TypedDict):
    """A closed trade whose IBKR fills exist but realized_pnl sums to 0 — the
    dropped-CommissionReport fingerprint detected by MissingBrokerPnlDetector."""

    id: UUID
    ticker: str
    direction: str
    pnl_points: Decimal
    closed_at: datetime
    fill_count: int


class OpenPositionFillDict(TypedDict):
    """An IBKR fill linked to an open/closing Keryx trade, enriched with trade context."""

    id: UUID
    keryx_trade_id: Optional[UUID]
    ibkr_exec_id: str
    ibkr_order_id: int
    ticker: str
    side: str
    quantity: Decimal
    price: Decimal
    executed_at: datetime
    trade_direction: Optional[str]
    trade_entry_price: Optional[Decimal]
    trade_status: Optional[str]


class PositionMismatchDict(TypedDict):
    """A mismatch between IBKR and Keryx position for a ticker."""

    ticker: str
    ibkr_quantity: int  # signed net position from IBKR
    keryx_quantity: int  # signed aggregate from Keryx
    difference: int  # ibkr - keryx


class IbkrExecutionInput(TypedDict, total=False):
    """Input data for upserting an IBKR execution record.

    Required fields use total=False because TypedDict doesn't support
    mixing required/optional — callers must provide all non-Optional fields.
    """

    keryx_trade_id: Optional[UUID]
    ibkr_exec_id: str
    ibkr_order_id: int
    ibkr_perm_id: int
    acct_number: str
    ticker: str
    side: str
    quantity: float
    price: float
    avg_price: float
    cum_qty: float
    exchange: str
    order_ref: Optional[str]
    client_id: Optional[int]
    commission: Optional[float]
    commission_currency: Optional[str]
    realized_pnl: Optional[float]
    executed_at: datetime
    contract_ticker: Optional[str]


# =============================================================================
# Price TypedDicts
# =============================================================================


class PriceRow(TypedDict):
    """Raw database row from prices table."""

    id: int
    created_at: datetime
    ticker: str
    price: Decimal
    source: str  # "TV" or "IBKR"


class PriceDict(TypedDict):
    """Price data for internal use."""

    ticker: str
    price: float
    timestamp: datetime
    source: str


class RecentPriceRow(TypedDict):
    """Partial price row for recent price queries."""

    price: float
    created_at: datetime


class PriceTimestampRow(TypedDict):
    """Partial price row for date-based queries."""

    timestamp: datetime
    price: float
    volume: NotRequired[Optional[int]]
    contract_ticker: NotRequired[Optional[str]]


class ReferencePriceRow(TypedDict):
    """Partial price row for reference price queries."""

    price: float
    created_at: datetime
    source: str


# =============================================================================
# Trading Profile TypedDicts
# =============================================================================


class TradingProfileRow(TypedDict, total=False):
    """Raw database row from trading_profiles table."""

    name: str
    settings: JsonValue  # JSONB config (qualification + management settings)
    is_active: bool
    is_system: bool
    description: Optional[str]
    created_at: datetime
    updated_at: datetime


# =============================================================================
# Backtest TypedDicts
# =============================================================================


class BacktestRunRow(TypedDict, total=False):
    """Raw database row from backtest_runs table."""

    id: UUID
    name: Optional[str]
    profile_name: Optional[str]
    config_snapshot: JsonValue
    date_range_start: date
    date_range_end: date
    ticker: str
    quantity: int
    status: str  # "running", "completed", "failed", "cancelled"
    started_at: datetime
    completed_at: Optional[datetime]
    error_message: Optional[str]
    data_availability: Optional[JsonValue]
    summary: Optional[JsonValue]
    group_id: Optional[UUID]


# =============================================================================
# Event/Error TypedDicts
# =============================================================================


class EventRow(TypedDict, total=False):
    """Raw database row from events table."""

    id: UUID
    event_type: str
    payload: JsonValue
    created_at: datetime


# =============================================================================
# Configuration TypedDicts
# =============================================================================


class SystemConfigDict(TypedDict, total=False):
    """System configuration dict.

    Used by ProfileConfigService: has timezone, market hours, etc.
    Built in main.py via SystemConfig.model_dump() + trade_alert_qualification.
    """

    # From SystemConfig.model_dump()
    timezone: str
    market_open: str
    market_close: str

    # Added from profile config
    trade_alert_qualification: JsonValue


class BacktestPositionConfigDict(TypedDict):
    """Position config nested in BacktestParamsDict."""

    ticker: str
    quantity: int


class BacktestParamsDict(TypedDict, total=False):
    """Legacy params dict for backtest execution.

    Built by _config_to_params() from BacktestRunConfig.
    TODO: Refactor _run_single_day_impl to use BacktestRunConfig directly,
    then delete this TypedDict.
    """

    # Required fields
    date: str  # ISO format date string
    ticker: str
    quantity: int
    profile_name: str
    position_config: BacktestPositionConfigDict

    # Qualification config
    trade_alert_qualification: JsonValue

    # Management config
    max_open_contracts_rth: int
    # Management settings
    allow_opening_trades_during_extended_hours: bool
    extended_hours_start: str  # Literal["post_1300", "post_1500"]
    close_trades_before_on_session: bool
    go_flat_friday: bool

    # Optional - added conditionally
    backtest_run_id: str
    skip_qualification: bool
    # Alert-source selector for replay: "backfill" (default) or "live".
    # See AlertRepository.get_trade_alerts_for_backtest for semantics.
    alert_origin: str


# =============================================================================
# Qualification Config TypedDicts
# =============================================================================
# These capture the exact shape of config passed to TradeAlertQualifier.
# Each nested TypedDict has total=False because all fields have defaults,
# but the structure itself documents what fields are expected.


class BBPctbTrendGateConfigDict(TypedDict, total=False):
    """BB %B trend gate configuration."""

    enabled: bool  # Default: False
    lookback_bars: int  # Default: 8
    extreme_threshold: float  # Default: 0.80


class TrendFilterGateConfigDict(TypedDict, total=False):
    """HTF trend filter gate configuration."""

    enabled: bool  # Default: False
    timeframe: str  # Default: "60"
    ma_period: int  # Default: 50
    ma_type: str  # "ema" | "sma", default "ema"
    chop_band: float  # Default: 0.0 (binary)


class TradeGatesConfigDict(TypedDict, total=False):
    """Collection of all trade gate configurations."""

    bb_pctb_trend: BBPctbTrendGateConfigDict
    trend_filter: TrendFilterGateConfigDict


class QualificationConfigDict(TypedDict, total=False):
    """
    Complete qualification configuration passed to TradeAlertQualifier.

    This is the canonical type for qualification config. It captures ALL fields
    that the qualifier accesses, with proper nested structure.

    All fields are optional with sensible defaults in the qualifier.
    Gates are disabled by default.
    """

    # === Trade Gates (optional, all disabled by default) ===
    gates: TradeGatesConfigDict


class KeyLevelSettingsDict(TypedDict, total=False):
    """Key level sub-settings within TakeProfitSettingsDict."""

    enabled: bool
    max_targets: int
    distribution: list[int]
    min_target_spacing: float


class RemainderSettingsDict(TypedDict, total=False):
    """Remainder take profit settings."""

    enabled: bool
    points: float


class TighterStopSettingsDict(TypedDict, total=False):
    """Tighter stop settings."""

    enabled: bool
    stop_points: float
    trigger_points: float


class ResolvedTargetDict(TypedDict, total=False):
    """Level resolved by the KL TP resolver at trade creation.

    Contains level information only — quantity is assigned separately
    by distribute_contracts() in trade_service._create_trade().
    """

    level_name: str  # e.g. "prior_rth_high"
    level_price: float  # e.g. 6045.50 (raw boundary price)
    target_price: float  # e.g. 6045.50 (after health adjustment, no offset)
    target_points: float  # e.g. 18.5 (from entry to target)
    tier: int  # 1, 2, or 3
    zone_health: float  # 0.0-1.0, present when FVG target was health-adjusted
    tvid: str  # 6-digit TVID from zone's TradingView alert (FVG targets only)


class StopLossSettingsDict(TypedDict, total=False):
    """Stop loss configuration.

    Profile level: `initial` (points template) + optional `tighter`.
    Trade level: `price` (resolved absolute) + optional `tighter`.
    """

    initial: Optional[float]  # Points against entry (profile config template)
    price: Optional[float]  # Absolute stop price (resolved at trade creation)
    level: NotRequired[str]  # Level/zone name the stop is placed at (manual trades)
    level_updated_at: NotRequired[str]  # ISO timestamp when VWAP level last updated
    tvid: NotRequired[str]  # 6-digit TVID when stop is at an FVG zone boundary
    tighter: Optional[TighterStopSettingsDict]
    stop_on_tp_points: NotRequired[float]


class FixedTwoTpSettingsDict(TypedDict, total=False):
    """Fixed two-target TP config (profile-side only; resolved to targets[] at creation)."""

    enabled: bool
    tp1_pts: float
    tp1_qty: int
    tp2_pts: float
    tp2_qty: int


class TakeProfitSettingsDict(TypedDict, total=False):
    """Take profit resolver configuration (profile config only).

    Controls how targets[] are built at trade creation time.
    Trade-level exit_settings uses targets[] directly, not this dict.
    """

    min_level_distance_points: float
    key_level: Optional[KeyLevelSettingsDict]
    remainder: Optional[RemainderSettingsDict]
    fallback_pts: NotRequired[float]
    fixed_twotp: NotRequired[FixedTwoTpSettingsDict]


class TargetDict(TypedDict, total=False):
    """Single take-profit target in the unified targets[] list.

    All TP sources (key level, remainder, manual) share this shape.
    """

    points: float  # Points from entry to trigger (always positive)
    quantity: int  # Contracts to close. 0 = all remaining (remainder only)
    level: str  # Level identifier (e.g. "rvw_w", "D21EMA", "custom", "remainder")
    origin: str  # "auto" (system-resolved) or "manual" (user-set via UI)
    status: str  # "pending" or "filled"
    level_price: NotRequired[float]  # Absolute price of the structural level (auto only)
    level_updated_at: NotRequired[str]  # ISO timestamp when VWAP level last updated
    tvid: NotRequired[str]  # 6-digit TVID from zone's TradingView alert (FVG targets only)
    order_id: NotRequired[str]  # IBKR limit order ID managing this target


class ExitSettingsDict(TypedDict, total=False):
    """
    Exit settings from profile or trade config.

    Matches schemas.trading_profiles.ExitSettings structure.
    """

    # Stop loss (initial + optional tighter stop)
    stop_loss: Optional[StopLossSettingsDict]

    # Unified take profit (key level + remainder)
    take_profit: Optional[TakeProfitSettingsDict]

    # Time-based exit rules
    time_based: NotRequired[dict[str, object]]

    # Unified take profit targets list
    targets: NotRequired[list[TargetDict]]

    # MAC SMA exit config
    sma_exit: NotRequired[dict[str, object]]
    ema_cross: NotRequired[dict[str, object]]


# =============================================================================
# Qualification Result Types
# =============================================================================


class NearestLevelDict(TypedDict):
    """Nearest support/resistance level from qualification."""

    name: str
    price: float
    distance: float
    side: str  # "above" or "below" - where price is relative to level


# =============================================================================
# Trade Stats Types
# =============================================================================


class TagAnalysisDict(TypedDict):
    """Performance stats for a single tag."""

    count: int
    wins: int
    total_pnl: float


class TimeOfDayAnalysisDict(TypedDict):
    """Performance stats for a time-of-day bucket."""

    count: int
    wins: int
    win_rate: float
    total_pnl: float
    avg_pnl: float
    total_points: float
    avg_points: float
    by_source: dict[str, int]


class SourcePerformanceDict(TypedDict):
    """Performance stats for a single alert source (REV, MAC, etc.)."""

    count: int
    wins: int
    losses: int
    win_rate: float
    total_pnl: float
    avg_pnl: float
    total_points: float
    avg_points: float


class QualificationExportRow(TypedDict):
    """Row from qualification export query (JOIN trade_alert_qualifications + trade_alerts)."""

    id: UUID
    source: str
    ticker: str
    direction: str
    price: Decimal
    alert_timestamp: datetime
    qualification_details: str | dict[str, object] | None
    trade_skip_reason: str | None
    qual_created_at: datetime


class SourceQualBreakdownDict(TypedDict):
    """Per-source qualification outcome counts."""

    total: int
    trade: int
    skip: int
    exit_only: int
    skip_reasons: dict[str, int]


class SkipReasonSourceDetail(TypedDict):
    """Per-source detail for a single skip reason."""

    total: int
    dates: dict[str, int]


class SkipReasonDetail(TypedDict):
    """Full detail for a single skip reason: total + per-source with dates."""

    total: int
    by_source: dict[str, SkipReasonSourceDetail]


class QualificationBreakdownDict(TypedDict):
    """Full qualification funnel breakdown — all outcomes, not just skips."""

    total_alerts: int
    by_action: dict[str, int]
    by_source: dict[str, SourceQualBreakdownDict]
    skip_detail: dict[str, SkipReasonDetail]
    per_day: dict[str, int]


class TradeStatsDict(TypedDict, total=False):
    """Comprehensive trade statistics returned by compute_full_trade_stats."""

    total_trades: int
    wins: int
    losses: int
    win_rate: float
    total_pnl_dollars: float
    total_points: float
    avg_win_dollars: float
    avg_loss_dollars: float
    profit_factor: float
    exit_breakdown: dict[str, int]
    source_breakdown: dict[str, int]
    source_performance: dict[str, SourcePerformanceDict]
    tag_analysis: dict[str, TagAnalysisDict]
    time_of_day_analysis: dict[str, TimeOfDayAnalysisDict]
    max_drawdown: float


# =============================================================================
# Alert Service Types
# =============================================================================


class FVGZoneDict(TypedDict, total=False):
    """Fair Value Gap zone for qualification.

    Note: Zones come from different sources with different field names:
    - Parser output uses: direction, top, bottom
    - DB/repository uses: direction, top_price, bottom_price, filled, created_at
    The qualifier handles both formats via .get() with fallbacks.
    """

    # Common fields
    direction: str  # "demand", "supply", "bullish", "bearish"
    ticker: str
    age_minutes: int

    # Parser format
    top: float
    bottom: float

    # DB/repository format (alternatives)
    name: str  # Alternative to direction
    top_price: float
    bottom_price: float
    filled: bool
    timestamp: datetime  # Alternative to created_at
    created_at: datetime
    tvid: Optional[str]


class GapMetadataDict(TypedDict, total=False):
    """Gap metadata from KDL alerts."""

    distance: float
    direction: str  # "up" or "down"
    fill_price: float


class MarketConditionsDict(TypedDict, total=False):
    """Market conditions for qualification."""

    placeholder: Optional[bool]  # Reserved for future qualification context signals.


# =============================================================================
# Qualifier Internal Types (return types for _qualification.py methods)
# =============================================================================


class LevelEntryDict(TypedDict, total=False):
    """Level entry in levels dict - can be simple price or rich data."""

    price: float
    display_name: str
    ticker: str
    created_at: datetime


# Level value: covers all forms of level dict entries
LevelValue = Union[float, LevelEntryDict, LevelLookupDict, EnrichedLevelDict]

# Levels dict: maps level names to typed level values.
# Used by level tier functions, qualification, and key level TP.
LevelsDict = Mapping[str, LevelValue]


class DataCompletenessDict(TypedDict):
    """Return type of _assess_data_completeness()."""

    missing: list[str]


# =============================================================================
# Qualification Trace Types
# =============================================================================


class QualificationStepDict(TypedDict, total=False):
    """A single step in the qualification trace."""

    check: str
    effect: str
    against: Optional[str]
    reported_at: Optional[str]  # ISO format string


class QualificationAlertInfoDict(TypedDict):
    """Alert info at start of qualification."""

    direction: str


class QualificationResultInfoDict(TypedDict):
    """Result info at end of qualification."""

    action: str


class QualificationTraceDict(TypedDict):
    """Complete qualification trace structure."""

    alert: QualificationAlertInfoDict
    steps: list[QualificationStepDict]
    result: QualificationResultInfoDict


class QualificationHandlerResultDict(TypedDict, total=False):
    """Return type for AlertQualifierSubscriber.handle().

    Contains the synchronous qualification outcome used by backtester.
    Event bus ignores return value.
    """

    action: str  # "qualified", "disqualified", "error"
    reason: str  # Error/disqualification reason
    qualification_tags: list[str]
    trade_alert_qualification_id: Optional[str]


class TradeOpeningHandlerResultDict(TypedDict, total=False):
    """Return type for TradeOpeningSubscriber.handle().

    Contains the synchronous trade opening outcome used by backtester.
    Event bus ignores return value.
    """

    action: str  # "opened", "skip", "error"
    reason: Optional[str]
    trade: Optional[TradeRow]


# =============================================================================
# Service Operation Results
# =============================================================================


class ContextAlertResult(TypedDict, total=False):
    """Result from context alert storage operations.

    Used by ContextAlertService for levels, zones, conditions, and gap operations.
    All operations return status and type; other fields vary by operation type.
    """

    # Common fields (always present)
    status: str  # "ok" or "error"
    type: str  # "level", "levels", "zone", "zone_new", "zone_fill", "market_conditions"

    # Single item operations
    name: str  # level name (store_level)
    price: float  # level price (store_level)
    zone_type: str  # zone type (store_zone, invalidate_zone)

    # Batch operations
    count: int  # number of items stored (store_levels_batch)

    # Market conditions
    ticker: str  # ticker symbol
    opinion: int  # opinion score

    # Directional overlay (store_directional_state)
    source: str  # directional source (RSIDIR, TRCDIR)
    direction: str  # bull / bear / none

    # Error/edge case fields
    message: str  # error message
    error: str  # parse error description
    storage: str  # storage status (e.g., "disabled")


# =============================================================================
# CSV Backfill TypedDicts
# =============================================================================
# Parsed rows from TradingView CSV exports for historical data backfill.
# Each type represents the output of parse_row_by_type() in alerts_backfill.py.


class BackfillTradeAlertRow(TypedDict):
    """Parsed trade alert from CSV backfill."""

    created_at: datetime
    ticker: str
    direction: Literal["bullish", "bearish"]
    price: Decimal
    source: str
    tv_alert_message: str
    metadata: TradeAlertMetadataDict | None
    alert_tvid: str | None
    zone_tvid: str | None


class BackfillLevelRow(TypedDict):
    """Parsed level from CSV backfill."""

    created_at: datetime
    ticker: str
    name: str
    price: Decimal
    display_name: str
    source: str
    tv_alert_message: str


class BackfillZoneRow(TypedDict):
    """Parsed zone from CSV backfill."""

    created_at: datetime
    ticker: str
    name: str
    top_price: Decimal
    bottom_price: Decimal
    source: str
    tv_alert_message: str
    tvid: str | None


class BackfillLevelAlertRow(TypedDict):
    """Parsed level alert (proximity alert) from CSV backfill."""

    created_at: datetime
    ticker: str
    source: str
    level_name: str
    level_price: Decimal
    current_price: Decimal
    distance: Decimal
    proximity_type: str
    tv_alert_message: str


# =============================================================================
# Trade Service TypedDicts
# =============================================================================


class PartialCloseResultDict(TypedDict):
    """Result of a partial close operation."""

    exit_record: "TradeExitRow"
    remaining_quantity: int
    pnl_points: float
    pnl_dollars: float
    trade_closed: bool


class TickerPriceInfoDict(TypedDict):
    """Price info for a single ticker in _build_ticker_prices."""

    current: Optional[float]
    reference: Optional[float]
    reference_type: str


class PositionPnlUpdateEntryDict(TypedDict):
    """Single position P&L update entry for WebSocket broadcast."""

    id: str
    current_price: float
    points: float
    pnl_pct: float
    pnl_dollars: float
    peak_pnl_pts: float
    peak_pnl_dollars: float
    max_drawdown_pts: float
    max_drawdown_dollars: float
    price_updated_at: str


class PnlSummaryDict(TypedDict):
    """Summary of P&L totals for WebSocket broadcast."""

    open_count: int
    closed_count: int
    pending_count: int
    total_pnl_dollars: float
    total_points: float


class PositionsPnlUpdateDict(TypedDict):
    """Result of get_positions_pnl_update for WebSocket broadcast."""

    open_positions: list[PositionPnlUpdateEntryDict]
    closed_count: int
    pending_count: int
    summary: PnlSummaryDict
    ticker_prices: dict[str, TickerPriceInfoDict]


# =============================================================================
# TimeContext TypedDicts (pre-loaded data in context/time.py)
# =============================================================================


class TimeContextLevelDict(TypedDict):
    """Level data pre-loaded in TimeContext for backtesting."""

    name: str
    price: float
    timestamp: datetime
    display_name: Optional[str]


class TimeContextZoneDict(TypedDict):
    """Zone data pre-loaded in TimeContext for backtesting."""

    id: int
    direction: str
    top: float
    bottom: float
    created_at: datetime
    invalidated_at: Optional[datetime]
    tv_alert_message: Optional[str]
    tvid: NotRequired[Optional[str]]


class ActiveZoneDict(TypedDict):
    """Active zone returned by TimeContext.get_active_zones()."""

    direction: str
    top: float
    bottom: float
    created_at: datetime
    tv_alert_message: NotRequired[Optional[str]]
    tvid: NotRequired[Optional[str]]


class ZoneLikeDict(TypedDict, total=False):
    """Polymorphic zone dict covering ActiveZoneDict, FVGZoneDict, and DB rows.

    Used by level tier functions that accept zones from multiple sources
    with different field names (top vs top_price, created_at vs timestamp).
    All fields optional so any zone format is structurally compatible.
    """

    direction: str
    name: str
    top: float
    bottom: float
    top_price: float
    bottom_price: float
    created_at: datetime
    timestamp: datetime
    ticker: str
    health: float
    tv_alert_message: Optional[str]


class CacheStatsDict(TypedDict):
    """Cache statistics from TimeContext cache."""

    entries: int
    tickers: list[str]
    dates: list[date]


# Union type for all backfill row types
class BackfillGapRow(TypedDict):
    """Parsed gap from CSV backfill (assembled from KDL gap fields)."""

    created_at: datetime
    ticker: str
    source: str  # Always "KDL" — gaps come from KDL alerts
    distance: Decimal
    direction: str  # "up" or "down"
    fill_price: Decimal
    tv_alert_message: str


BackfillRow = Union[
    BackfillTradeAlertRow,
    BackfillLevelRow,
    BackfillZoneRow,
    BackfillLevelAlertRow,
    BackfillGapRow,
]


# =============================================================================
# Qualification Data Contract
# =============================================================================


@dataclass
class QualificationData:
    """Data gathered for trade alert qualification.

    Both live (DB queries) and backtest (TimeContext) paths must produce
    this same structure. This typed contract prevents the two paths from
    drifting apart — mypy catches missing fields at compile time.
    """

    levels: Mapping[str, LevelValue]
    fvg_zones: list[FVGZoneDict]
    alert_time: Optional[datetime]
    market_conditions: Optional[MarketConditionsDict]
    bb_pctb_series: Optional[list[tuple[datetime, float]]]
