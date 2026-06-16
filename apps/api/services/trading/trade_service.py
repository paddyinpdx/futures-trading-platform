"""
Trade Service - Public API for trade management

Manages trade lifecycle: qualification, entry, monitoring, exit.
This is the ONLY public API for trade operations.

Usage:
    from services.trading import TradeService

    trade_service = TradeService(db_pool=db_pool, system_config=system_config)

    # Open a trade
    trade = await trade_service.open_trade(alert, profile)

    # Check for exits
    closed = await trade_service.check_exits(ticker, price, levels)

    # Close a trade
    trade = await trade_service.close_trade(trade_id, reason, exit_price)
"""

import asyncio
import json
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, List, Literal, Optional, cast
from uuid import UUID

import asyncpg
import pytz

from context import TimeContext
from domain import Trade
from domain.types import (
    BracketRow,
    ExitSettingsDict,
    JsonValue,
    ParsedTradeAlertDict,
    PartialCloseResultDict,
    PositionPnlUpdateEntryDict,
    ResolvedTargetDict,
    PositionsPnlUpdateDict,
    QualificationConfigDict,
    StopLossSettingsDict,
    TakeProfitSettingsDict,
    TighterStopSettingsDict,
    TargetDict,
    TickerPriceInfoDict,
    TradeActionResultDict,
    TradeAlertWithQualification,
    TradeCreateInput,
    IbkrExecutionRow,
    TradeRow,
    TradeRowWithContext,
    ZoneLikeDict,
)
from repositories import Repositories
from repositories.alerts import AlertRepository
from repositories.trades import PartialExitInput
from schemas.system_config import SystemConfig
from services.trading._placeholder_tp import (
    enforce_bracket_invariant,
    pad_targets_with_placeholders,
)
from schemas.trading_profiles import (
    ExitSettings,
    PositionSettings,
    ProfileSettings,
)
from services.profile_config import get_profile_config_service
from utils.config import get_trading_account_label
from utils.exceptions import (
    CircuitBreakerBlockedError,
    DirectionChangeBlockedError,
    PartialCloseRaceLostError,
)

from utils.instruments import compute_open_trade_pnl, get_contract_multiplier, is_market_open
from utils.tvid import lookup_zone_tvid
from events import (
    TradeClosedEvent,
    TradeOpenedEvent,
    TradePendingApprovalEvent,
    TradePendingEvent,
    TradePartialCloseEvent,
    TradeSettingsChangedEvent,
    TradeTriggeredEvent,
    get_event_bus,
)
from utils.log_labels import exec_context_label, exit_label, pnl_icon, source_icon
from utils.logger import log_debug, log_error, log_info, log_warning
from services.notification_service import notify
from services.price_provider import PriceProvider
from services.trading.bracket_controller import TERMINAL_STATES, BracketController
from services.trading.trade_logger import TradeLogger
from utils.time import now_pt, session_range_utc, today_pt, trading_date_for

# Import private modules (internal use only)
from ._key_level_tp import (
    FALLBACK_TP2_MULTIPLIER,
    compute_remainder_points,
    distribute_contracts,
    resolve_key_level_targets,
    top_up_with_fallback,
)
from ._fixed_twotp import (
    build_fixed_twotp_targets,
    get_fixed_twotp_cfg,
)
from ._zone_health_tracker import get_zone_health_tracker
from ._qualification import TradeAlertQualificationResult, TradeAlertQualifier
from ._exit_orchestration import TradeMonitoringResult
from ._tp_attribution import resolve_tp_fill_label
from .trade_monitoring_service import TradeMonitoringService

# Type checking imports
if TYPE_CHECKING:
    from brokers.ibkr.client import IBKRClient
    from services.trading.trade_state_service import TradeStateService


# Module-level set to prevent repeated alerts for trades stuck in closing state
_closing_alerted: set[UUID] = set()


# Direction-change close → new-entry handoff. The opposing close is a Path-3 MKT
# exit whose fill (and the resulting flat IBKR position) lands a few seconds
# after placement; the new entry must wait for that confirmation or the
# open-position guard aborts it against the not-yet-closed opposite position
# (the 2026-06-02 HTFPVTSWP-short-after-FVGREV-long incident). Prod closes fill
# within ~5s; 12s leaves margin. See _await_ibkr_flat_for_direction_change.
DIRECTION_CHANGE_FLAT_TIMEOUT_S = 12.0
DIRECTION_CHANGE_FLAT_POLL_S = 0.25


# Per-trade finalize serialization. A single Path-3 exit fill triggers
# finalize from several concurrent asyncio tasks: the execDetails fill
# callback, plus the reactive closure hook fired once per leg transitioning
# into a terminal IBKR status (the exit MKT order AND every cancelled bracket
# child). Each task ran loop.create_task'd, interleaving at every await, so
# they all read status='closing' before any close_trade committed and each
# wrote its own trade_exits row — trade d4c5bc3e (2026-05-22) fanned a single
# 2-contract exit into 10 rows. This lock makes the read-status → write-exit →
# flip-to-closed sequence atomic per trade so only the first finalize wins;
# the rest re-read status='closed' and bail. An in-process lock suffices: only
# the single API process holding the IBKR connection runs these event-driven
# finalizes (the stuck-closing reconciler runs in that same process too).
_finalize_locks: dict[UUID, asyncio.Lock] = {}


def _get_finalize_lock(trade_id: UUID) -> asyncio.Lock:
    """Get-or-create the per-trade finalize lock.

    Safe without its own guard: the get-or-create has no await between the
    lookup and the insert, so it is atomic under asyncio's single-threaded
    scheduling.
    """
    lock = _finalize_locks.get(trade_id)
    if lock is None:
        lock = asyncio.Lock()
        _finalize_locks[trade_id] = lock
    return lock


def _strip_fvg_price_suffix(level_name: str) -> str:
    """Strip trailing price from FVG names: 'fvg_supply_bottom_6050.0' -> 'fvg_supply_bottom'."""
    if not level_name.startswith("fvg_"):
        return level_name
    parts = level_name.rsplit("_", 1)
    if len(parts) == 2:
        try:
            float(parts[1])
            return parts[0]
        except ValueError:
            pass
    return level_name


def _legacy_compute_exit_reason(
    kind: Literal["tp", "sl"],
    bracket: BracketRow,
    trade: TradeRow,
) -> str:
    """Fallback exit_reason computation for pre-Chunk-2 trades.

    Returns whatever the pre-refactor `_handle_bracket_exit_fill` would
    have produced — `tp:<level>` resolved from `exit_settings.targets` for
    TP fills, or the static `"stop_loss"` for SL fills. Only invoked when
    `keryx_orders.exit_reason` is NULL on the leg (trades placed before
    the column-population work landed). New trades read the column
    directly and never reach this code.
    """
    if kind == "sl":
        return "stop_loss"
    tp_rank = int(bracket.get("tp_rank", 0))
    level = "unknown"
    es_raw = trade.get("exit_settings")
    if isinstance(es_raw, str):
        es_raw = json.loads(es_raw)
    if isinstance(es_raw, dict):
        targets_list = es_raw.get("targets")
        array_idx = tp_rank - 1
        if isinstance(targets_list, list) and 0 <= array_idx < len(targets_list):
            t = targets_list[array_idx]
            if isinstance(t, dict):
                level = str(t.get("level") or "unknown")
    return f"tp:{level}"


# =============================================================================
# Result Types
# =============================================================================


@dataclass
class PendingTradeDecision:
    """Decision to trigger a pending trade."""

    pending_trade: TradeRow
    trigger_price: float
    trade_alert_qualification_id: Optional[UUID] = None
    alert_id: Optional[UUID] = None


class TradeService:
    """
    Manages trade lifecycle: qualification, entry, monitoring, exit.

    This service consolidates functionality from:
    - TradeManager (orchestration)
    - TradeMonitoringService (exit checking)

    Design principles:
    - Single public API for all trade operations
    - Does NOT call other services (orchestrator pattern)
    - All external data passed in via method parameters
    - Uses Repositories for data access
    """

    def __init__(
        self,
        db_pool: asyncpg.Pool,
        system_config: SystemConfig,
        price_provider: Optional[PriceProvider] = None,
        qualification_config: Optional[QualificationConfigDict] = None,
        ibkr_client: Optional["IBKRClient"] = None,
        ibkr_mode: Optional[str] = None,
    ):
        self.db = db_pool
        self.system_config = system_config
        self.tz: pytz.BaseTzInfo = pytz.timezone(system_config.timezone)
        self._ibkr = ibkr_client
        self._ibkr_mode = ibkr_mode

        self.repos = Repositories(db_pool)
        self.trade_repo = self.repos.trades
        self.alert_repo = AlertRepository(db_pool)

        self._trade_logger = TradeLogger(self.repos)

        self.bracket: Optional[BracketController] = (
            BracketController(
                ibkr_client,
                self.trade_repo,
                self._trade_logger,
                exec_repo=self.repos.ibkr_executions,
                keryx_orders_repo=self.repos.keryx_orders,
                ibkr_orders_repo=self.repos.ibkr_orders,
            )
            if ibkr_client is not None
            else None
        )
        # Convenience alias for the Keryx-intent repository — used by the
        # close path to look up the most recent exit-leg's broker order id.
        self._keryx_orders_repo = self.repos.keryx_orders

        self.price_provider = price_provider

        self.market_open = self._parse_time(system_config.market_open)
        self.market_close = self._parse_time(system_config.market_close)

        # Initialize qualifier (for alert processing)
        # qualification_config comes from profile settings (passed at init)
        self._qualification_config: QualificationConfigDict = qualification_config or {}
        self.qualifier = TradeAlertQualifier(self._qualification_config, self.tz)

        # Initialize alert processing service (handles qualification pipeline)
        # Import here to avoid circular dependency: services/__init__ → alert_processing
        # → services.trading._qualification → services.trading → trade_service
        from services.alert_processing import TradeAlertProcessingService

        self.alert_service = TradeAlertProcessingService(
            db_pool, system_config, price_provider, qualification_config
        )

        # Initialize trade monitoring service (exit checking)
        self._monitoring = TradeMonitoringService(db_pool, system_config)

        self._state_service: Optional["TradeStateService"] = None

        ibkr_label = self._ibkr_mode.upper() if self._ibkr_mode else "NONE"
        mode = "LIVE" if system_config.live_trading else "PAPER"
        log_info(f"TradeService initialized: ibkr={ibkr_label}, mode={mode}")

    # =========================================================================
    # PUBLIC API - Trade Lifecycle
    # =========================================================================

    async def open_trade(
        self,
        alert: ParsedTradeAlertDict,
        time_context: TimeContext,
        account_name: Optional[str] = None,
        backtest_run_id: Optional[str] = None,
        existing_alert_id: Optional[str] = None,
        position_config: Optional[PositionSettings] = None,
        profile_name: Optional[str] = None,
    ) -> TradeActionResultDict:
        """
        Process a trade alert and potentially open a trade.

        This is the main entry point for opening trades. It:
        1. Processes the alert through qualification pipeline
        2. Opens a trade or creates a pending order

        Args:
            alert: Alert data dictionary
            time_context: For backtesting/simulation
            account_name: Account to use (e.g., "Backtest")
            backtest_run_id: ID of backtest run if applicable
            existing_alert_id: Existing alert ID to link to
            position_config: Position settings (ticker, quantity) - validated Pydantic model
            profile_name: Profile to use for exit settings. If None, uses system default.

        Returns:
            Result dict with action, trade info, etc.
        """
        # Delegate alert processing to service
        result = await self.alert_service.process_trade_alert(
            alert, time_context, existing_alert_id
        )

        # Handle skip actions - return as-is with API-compatible format
        if result.action == "skip":
            response: TradeActionResultDict = {
                "action": "skip" if result.reason != "trading_disabled" else "disabled",
                "alert_id": str(result.alert_id) if result.alert_id else None,
            }
            if result.reason and result.reason != "trading_disabled":
                response["reason"] = result.reason.replace("_", " ")
            if result.trade_alert_qualification_id:
                response["trade_alert_qualification_id"] = str(result.trade_alert_qualification_id)
            if result.qualification_tags:
                response["qualification_tags"] = result.qualification_tags
            if result.qualification_result:
                # to_dict() returns dict[str, object], cast to JsonValue for TradeActionResultDict
                response["qualification"] = cast(
                    dict[str, "JsonValue"], result.qualification_result.to_dict()
                )
            return response

        # Handle ready_to_trade - open the trade
        if result.action == "ready_to_trade":
            # Alert ID must exist for ready_to_trade actions
            if result.alert_id is None:
                raise ValueError("ready_to_trade action requires alert_id")
            alert_id = result.alert_id

            # Open the trade
            try:
                trade = await self._create_trade(
                    alert_id,
                    alert,
                    trade_alert_qualification_id=result.trade_alert_qualification_id,
                    qualification_tags=result.qualification_tags,
                    qualification_result=result.qualification_result,
                    time_context=time_context,
                    account_name=account_name,
                    backtest_run_id=backtest_run_id,
                    position_config=position_config,
                    profile_name=profile_name,
                )
            except (CircuitBreakerBlockedError, DirectionChangeBlockedError) as e:
                log_info(f"Trade skipped: {e}")
                return {
                    "action": "skip",
                    "alert_id": str(result.alert_id),
                    "trade_alert_qualification_id": str(result.trade_alert_qualification_id)
                    if result.trade_alert_qualification_id
                    else None,
                    "reason": e.code.lower(),
                }
            return {
                "action": "opened",
                "trade_id": str(trade["id"]),
                "alert_id": str(result.alert_id),
                "trade_alert_qualification_id": str(result.trade_alert_qualification_id)
                if result.trade_alert_qualification_id
                else None,
                "trade": trade,
            }

        # Unexpected action - log and return error
        log_error(f"Unexpected alert processing action: {result.action}")
        return {
            "action": "error",
            "reason": f"unexpected action: {result.action}",
        }

    async def create_market_order_for_trade_alert(
        self,
        alert_id: UUID,
        alert: ParsedTradeAlertDict,
        trade_alert_qualification_id: Optional[UUID] = None,
        qualification_tags: Optional[list[str]] = None,
        qualification_result: Optional[TradeAlertQualificationResult] = None,
        account_name: Optional[str] = None,
        time_context: Optional[TimeContext] = None,
        backtest_run_id: Optional[str] = None,
        position_config: Optional[PositionSettings] = None,
        profile_name: Optional[str] = None,
        exit_settings_config: Optional[ExitSettings | ExitSettingsDict] = None,
        extra_exit_settings: Optional[dict[str, object]] = None,
    ) -> TradeActionResultDict:
        """
        Open a trade from an already-qualified alert.

        This method is used by the event-driven flow where TradeOpeningSubscriber
        receives a TradeAlertQualifiedEvent. Qualification has already been done
        by AlertQualifierSubscriber, so we skip re-qualification.

        Args:
            alert_id: Alert UUID (already stored)
            alert: Alert data dict
            trade_alert_qualification_id: UUID of confidence record (from qualification)
            qualification_tags: List of qualification tag strings
            qualification_result: Full qualification result with scores and context
            account_name: Account to use
            time_context: For backtesting
            backtest_run_id: ID of backtest run if applicable
            position_config: Position settings (ticker, quantity) - validated Pydantic model
            profile_name: Profile to use for exit settings (fallback when exit_settings_config not provided).
            exit_settings_config: Exit settings config to resolve (from active profile via subscriber).

        Returns:
            Result dict with action, trade info, etc.
        """
        # Open the trade
        try:
            trade = await self._create_trade(
                alert_id,
                alert,
                trade_alert_qualification_id=trade_alert_qualification_id,
                qualification_tags=qualification_tags,
                qualification_result=qualification_result,
                time_context=time_context,
                account_name=account_name,
                backtest_run_id=backtest_run_id,
                position_config=position_config,
                profile_name=profile_name,
                exit_settings_config=exit_settings_config,
                extra_exit_settings=extra_exit_settings,
            )
        except (CircuitBreakerBlockedError, DirectionChangeBlockedError) as e:
            return {
                "action": "skip",
                "alert_id": str(alert_id),
                "trade_alert_qualification_id": str(trade_alert_qualification_id)
                if trade_alert_qualification_id
                else None,
                "reason": e.code.lower(),
            }
        return {
            "action": "opened",
            "trade_id": str(trade["id"]),
            "alert_id": str(alert_id),
            "trade_alert_qualification_id": str(trade_alert_qualification_id)
            if trade_alert_qualification_id
            else None,
            "trade": trade,
        }

    async def _submit_limit_bracket_for_trade(
        self,
        trade: TradeRow,
        limit_price: float,
        exit_settings: Optional[ExitSettingsDict],
        cancel_on_failure: bool = True,
    ) -> TradeRow:
        """Submit the LMT entry bracket for an already-created pending trade.

        Used by both the manual-pending path and the approval-promotion path.
        Must be called only with trades in 'pending' status that have NOT yet
        been submitted to the broker.

        On failure, the trade row is marked 'cancelled' when
        ``cancel_on_failure=True`` (the manual-pending behavior) and a
        ValueError / RuntimeError is raised so the caller can surface the
        error to the operator. The approval-promotion path passes
        ``cancel_on_failure=False`` so it can roll the status back to
        ``pending_approval`` instead, letting the operator retry.

        Returns the refreshed trade row carrying any updates the bracket
        controller made (status, exit_settings) plus an injected
        `limit_price` for downstream broadcasters.
        """
        stop_loss_dict = (exit_settings or {}).get("stop_loss") or {}
        stop_loss_price = stop_loss_dict.get("price")
        if stop_loss_price is None or float(stop_loss_price) <= 0:
            if cancel_on_failure:
                await self.trade_repo.cancel_trade(trade["id"], status="cancelled")
            raise ValueError(
                f"_submit_limit_bracket_for_trade: cannot place broker order — "
                f"exit_settings.stop_loss.price missing or invalid (got {stop_loss_price!r})."
            )

        entry_oid = await self._place_broker_orders_for_trade(
            trade,
            stop_price=float(stop_loss_price),
            entry_limit_price=float(limit_price),
        )
        if entry_oid is None:
            if cancel_on_failure:
                refetched = await self.trade_repo.get_trade_by_id(trade["id"])
                if refetched and refetched.get("status") not in ("cancelled",):
                    await self.trade_repo.cancel_trade(trade["id"], status="cancelled")
            log_error(
                f"_submit_limit_bracket_for_trade: broker placement failed for trade {trade['id']}."
            )
            raise RuntimeError(f"Failed to place pending order at broker for trade {trade['id']}.")

        refreshed = await self.trade_repo.get_trade_by_id(trade["id"])
        if refreshed is None:
            raise RuntimeError(
                f"_submit_limit_bracket_for_trade: trade {trade['id']} disappeared after broker placement"
            )
        refreshed["limit_price"] = Decimal(str(limit_price))
        return refreshed

    async def create_limit_order_for_approval_required_trade_alert(
        self,
        alert_id: UUID,
        alert: ParsedTradeAlertDict,
        trade_alert_qualification_id: Optional[UUID] = None,
        qualification_tags: Optional[list[str]] = None,
        qualification_result: Optional[TradeAlertQualificationResult] = None,
        account_name: Optional[str] = None,
        position_config: Optional[PositionSettings] = None,
        profile_name: Optional[str] = None,
        exit_settings_config: Optional[ExitSettings | ExitSettingsDict] = None,
        extra_exit_settings: Optional[dict[str, object]] = None,
        approval_reasons: Optional[list[str]] = None,
        approval_window_end: Optional[str] = None,
    ) -> TradeActionResultDict:
        """
        Create a pending_approval trade from a qualified alert.

        Used by TradeOpeningSubscriber when the active profile's approval
        window is active. No broker contact is made — the trade row sits in
        'pending_approval' until the operator approves via
        POST /trades/{id}/approve, at which point it is promoted to 'pending'
        and a LMT bracket is submitted to IBKR.

        Live-only — callers must short-circuit in backtest mode.

        Args:
            alert_id: Alert UUID (already stored)
            alert: Alert data dict
            trade_alert_qualification_id: UUID of confidence record
            qualification_tags: List of qualification tag strings
            qualification_result: Full qualification result with scores and context
            account_name: Account to use
            position_config: Position settings (ticker, quantity)
            profile_name: Profile to use for exit settings (fallback when exit_settings_config not provided)
            exit_settings_config: Exit settings config to resolve (from active profile via subscriber)
            extra_exit_settings: Extra exit-setting overrides

        Returns:
            Result dict matching the create_market_order_for_trade_alert shape.
        """
        if position_config is None:
            config_service = get_profile_config_service()
            if config_service:
                position_config = await config_service.get_position_settings()
            else:
                raise ValueError("position_config required when profile config service unavailable")

        if account_name is None:
            account_name = get_trading_account_label(
                is_backtest=False, live_trading=self.system_config.live_trading
            )

        ticker = position_config.ticker or alert.get("ticker") or "MES"
        trade_quantity = position_config.quantity
        if qualification_result and qualification_result.adjusted_quantity is not None:
            trade_quantity = min(trade_quantity, qualification_result.adjusted_quantity)
        direction = alert.get("direction") or "bullish"

        # Use the alert's reference price as the initial proposed limit. The
        # operator can edit it via PATCH /trades/{id} before approving.
        alert_price = alert.get("price")
        if alert_price is None:
            raise ValueError(
                "create_limit_order_for_approval_required_trade_alert: alert.price required"
            )
        proposed_limit_price = float(alert_price)

        # Resolve exit_settings the same way the MKT alert path does.
        if exit_settings_config:
            resolved = self._resolve_exit_settings_from_config(
                exit_settings_config, proposed_limit_price, direction, None
            )
        else:
            if not profile_name:
                raise ValueError(
                    "profile_name is required when exit_settings_config is not provided"
                )
            resolved = await self._resolve_exit_settings(
                proposed_limit_price, direction, profile_name, alert.get("source")
            )
        exit_settings: ExitSettingsDict = resolved or {}

        # Merge extra_exit_settings (FVGREV stale_trade_be, BBREV targets/sma, etc.).
        if extra_exit_settings:
            for k, v in extra_exit_settings.items():
                exit_settings[k] = cast(JsonValue, v)  # type: ignore[literal-required]

        # Resolve key-level TP targets (tentative — will re-resolve when the
        # trade is promoted to pending and the actual limit price is known).
        await self._resolve_tentative_targets(
            exit_settings,
            proposed_limit_price,
            direction,
            ticker,
            trade_quantity,
            None,
        )

        # Bracket invariant: live LMT pending trades require stop + 2 qty>0 TPs.
        # We enforce it now (before approval) so the operator can see/edit the
        # full bracket shape, and so promotion to pending can submit straight
        # through without further normalization.
        if self._ibkr:
            if not exit_settings:
                raise ValueError(
                    "Bracket invariant: exit_settings required for approval-required pending orders"
                )
            exit_settings = cast(
                ExitSettingsDict,
                enforce_bracket_invariant(cast(dict[str, object], exit_settings), trade_quantity),
            )

        trade_data: TradeCreateInput = {
            "trade_alert_qualification_id": trade_alert_qualification_id,
            "ticker": ticker,
            "direction": direction,
            "entry_price": Decimal(str(proposed_limit_price)),
            "trading_account": account_name,
            "quantity": trade_quantity,
            "exit_settings": cast(JsonValue, exit_settings) if exit_settings else None,
            "opened_at": None,
            "alert_source": alert.get("source"),
        }

        trade = await self.trade_repo.create_pending_trade(trade_data, status="pending_approval")
        # Mirror the manual-pending convention so WS broadcasts carry limit_price
        # without re-fetching through the LATERAL join (which returns NULL for
        # pending_approval because no keryx_orders row exists yet).
        trade["limit_price"] = Decimal(str(proposed_limit_price))

        ctx = exec_context_label(is_backtest=False, ibkr_mode=self._ibkr_mode)
        log_info(
            f"TradePendingApprovalEvent: {ctx} {ticker} {direction} at ${proposed_limit_price} "
            f"(operator approval required)",
            "⚠️",
        )

        pending_logger = self._trade_logger
        await pending_logger.log(
            trade["id"],
            f"PENDING_APPROVAL: {direction} @ ${proposed_limit_price:.2f} "
            f"(awaiting operator approval)",
            datetime.now(pytz.UTC),
        )

        await get_event_bus().publish(
            "TradePendingApprovalEvent",
            TradePendingApprovalEvent(
                trade=trade,
                timestamp=datetime.now(pytz.UTC),
                alert_source=alert.get("source"),
                approval_reasons=approval_reasons or [],
                approval_window_end=approval_window_end,
            ),
        )

        return {
            "action": "opened",
            "trade_id": str(trade["id"]),
            "alert_id": str(alert_id),
            "trade_alert_qualification_id": str(trade_alert_qualification_id)
            if trade_alert_qualification_id
            else None,
            "trade": trade,
        }

    async def approve_pending_approval_trade(
        self,
        trade_id: UUID,
        limit_price_override: Optional[float] = None,
    ) -> TradeRow:
        """Operator approval of a pending_approval trade.

        Pipeline:
          1. Verify the trade is in 'pending_approval' state.
          2. If `limit_price_override` is provided, write it to entry_price
             (CAS-guarded on 'pending_approval' so we can't mutate price after
             a concurrent approval already kicked off broker submission).
          3. Promote 'pending_approval' → 'pending' atomically via
             TradeStateService.promote_pending_approval_to_pending. CAS miss
             raises so the operator sees the race.
          4. Submit the LMT bracket to IBKR via the shared helper.
          5. On broker failure, roll the status back to 'pending_approval' so
             the operator can retry. We do NOT cancel — the operator hasn't
             withdrawn intent, the broker just rejected the call.

        Returns the refreshed trade row (status='pending', limit_price set).
        """
        if self._state_service is None:
            from services.trading.trade_state_service import TradeStateService

            self._state_service = TradeStateService(self.trade_repo, get_event_bus())

        trade = await self.trade_repo.get_trade_by_id(trade_id)
        if trade is None:
            raise ValueError(f"approve_pending_approval_trade: trade {trade_id} not found")
        if trade.get("status") != "pending_approval":
            raise ValueError(
                f"approve_pending_approval_trade: trade {trade_id} is "
                f"{trade.get('status')!r}, not 'pending_approval'"
            )

        if limit_price_override is not None:
            if limit_price_override <= 0:
                raise ValueError(
                    f"approve_pending_approval_trade: limit_price_override must be positive "
                    f"(got {limit_price_override})"
                )
            updated = await self.trade_repo.update_pending_approval_entry_price(
                trade_id, Decimal(str(limit_price_override))
            )
            if updated is None:
                raise ValueError(
                    f"approve_pending_approval_trade: trade {trade_id} moved out of "
                    f"pending_approval before price override could be applied"
                )
            trade = updated

        alert_src = trade.get("alert_source")
        promoted = await self._state_service.promote_pending_approval_to_pending(
            trade_id, alert_source=alert_src if isinstance(alert_src, str) else None
        )
        if promoted is None:
            raise ValueError(
                f"approve_pending_approval_trade: trade {trade_id} moved out of "
                f"pending_approval before promotion (concurrent cancel/approve?)"
            )

        limit_price = float(promoted["entry_price"])
        exit_settings_raw = promoted.get("exit_settings")
        if isinstance(exit_settings_raw, str):
            exit_settings = cast(ExitSettingsDict, json.loads(exit_settings_raw))
        elif isinstance(exit_settings_raw, dict):
            exit_settings = cast(ExitSettingsDict, exit_settings_raw)
        else:
            exit_settings = cast(ExitSettingsDict, {})

        try:
            refreshed = await self._submit_limit_bracket_for_trade(
                promoted,
                limit_price=limit_price,
                exit_settings=exit_settings,
                cancel_on_failure=False,
            )
        except Exception:
            # Roll back to pending_approval so the operator can retry. If the
            # status moved past pending (e.g. fill landed inside the broker
            # call window), the revert CAS no-ops — that's correct.
            reverted = await self.trade_repo.revert_pending_to_pending_approval(trade_id)
            if reverted is not None:
                log_warning(
                    f"approve_pending_approval_trade: broker submission failed for "
                    f"trade {trade_id}; rolled back to pending_approval for retry."
                )
            raise

        log_info(
            f"Trade approved + LMT placed at IBKR: trade={str(trade_id)[:8]} "
            f"limit=${limit_price:.2f}"
        )

        return refreshed

    async def create_limit_order_for_manual_trade(
        self,
        alert_id: UUID,
        alert: ParsedTradeAlertDict,
        limit_price: float,
        trade_alert_qualification_id: Optional[UUID] = None,
        account_name: Optional[str] = None,
        ticker: Optional[str] = None,
        targets: Optional[list[TargetDict]] = None,
        price_stop_loss: Optional[float] = None,
        time_context: Optional[TimeContext] = None,
        position_config: Optional[PositionSettings] = None,
        profile_name: Optional[str] = None,
        backtest_run_id: Optional[str] = None,
        quantity_override: Optional[int] = None,
        exit_settings_override: Optional[ExitSettingsDict] = None,
    ) -> TradeRow:
        """
        Create a pending limit order that will open when limit price is reached.

        Args:
            alert_id: Alert UUID
            alert: Alert data dict
            limit_price: Price to wait for
            trade_alert_qualification_id: UUID of confidence record
            account_name: Account to use
            ticker: Ticker symbol
            targets: Tiered take profit targets [{points, quantity, level}]
            price_stop_loss: Absolute stop loss price
            time_context: For backtesting (uses context.current_time for opened_at)
            position_config: Position settings (ticker, quantity) - validated Pydantic model
            profile_name: Profile to use for exit settings. If None, uses active profile.
            quantity_override: Explicit quantity override (e.g., from manual trade UI)
        """
        # Get position config from profile or use provided override
        if position_config is None:
            config_service = get_profile_config_service()
            if config_service:
                position_config = await config_service.get_position_settings()
            else:
                raise ValueError("position_config required when profile config service unavailable")

        # Determine account label
        is_backtest = account_name == "Backtest"
        if not is_backtest and account_name is None:
            account_name = get_trading_account_label(
                is_backtest=False, live_trading=self.system_config.live_trading
            )

        ticker = ticker or position_config.ticker or alert.get("ticker") or "MES"
        trade_quantity = (
            quantity_override if quantity_override is not None else position_config.quantity
        )
        direction = alert.get("direction") or "bullish"

        # Extract timestamp from historical context if provided
        simulation_timestamp = time_context.current_time if time_context else None

        # Resolve from profile first, then overlay operator-supplied
        # price_stop_loss / targets — replacing the whole stop_loss block
        # with the operator's price drops the profile's tighter, stop_on_tp,
        # time_based, atr_scale config, so manual trades end up with no
        # tighter-stop management.
        exit_settings: ExitSettingsDict = {}
        if exit_settings_override is not None:
            exit_settings = exit_settings_override
        else:
            # Manual trades have NO profile exit default — there is no global
            # exit template. The operator supplies exits explicitly via the
            # price_stop_loss / targets overlay below; a trade with no stop is
            # rejected by the bracket invariant downstream.
            if not profile_name:
                active_profile = await self.repos.trading_profiles.get_active()
                if active_profile:
                    profile_name = active_profile["name"]

            if price_stop_loss is not None:
                sl = exit_settings.get("stop_loss") or StopLossSettingsDict()
                sl["price"] = price_stop_loss
                exit_settings["stop_loss"] = sl
            if targets is not None:
                unified: list[TargetDict] = [
                    TargetDict(
                        points=t["points"],
                        quantity=t["quantity"],
                        level=t.get("level", "custom"),
                        origin="manual",
                        status="pending",
                    )
                    for t in targets
                ]
                unified.sort(key=lambda x: x["points"])
                exit_settings["targets"] = unified

        # Resolve key-level TP targets (tentative — will re-resolve at fill time)
        await self._resolve_tentative_targets(
            exit_settings, limit_price, direction, ticker, trade_quantity, time_context
        )

        # Bracket invariant: live trades require a stop and exactly 2 qty>0 TPs
        # at insert time so submit_bracket can build the bracket from the row's
        # exit_settings without further normalization. Pad with placeholders if
        # fewer than 2 real targets were resolved. Backtests don't go to broker
        # and skip this normalization.
        if self._ibkr and not backtest_run_id:
            if not exit_settings:
                raise ValueError(
                    "Bracket invariant: exit_settings required for live pending orders "
                    "(missing stop_loss + TP targets)"
                )
            exit_settings = cast(
                ExitSettingsDict,
                enforce_bracket_invariant(cast(dict[str, object], exit_settings), trade_quantity),
            )

        # Build trade data for repository
        trade_data: TradeCreateInput = {
            "trade_alert_qualification_id": trade_alert_qualification_id,
            "ticker": ticker,
            "direction": direction,
            "entry_price": Decimal(str(limit_price)),
            "trading_account": account_name,
            "quantity": trade_quantity,
            # ExitSettingsDict is JSON-serializable, cast for TradeCreateInput
            "exit_settings": cast(JsonValue, exit_settings) if exit_settings else None,
            "opened_at": simulation_timestamp,
            "alert_source": alert.get("source"),
        }
        if backtest_run_id is not None:
            trade_data["backtest_run_id"] = UUID(backtest_run_id)

        # Create pending trade via repository
        trade = await self.trade_repo.create_pending_trade(trade_data)
        # limit_price lives on the keryx_orders entry leg, not trades.
        # Inject it into the in-memory dict so WS broadcasts of TradePendingEvent
        # carry it without a re-fetch through get_pending_trades_by_ticker.
        # Use Decimal to match the LATERAL-join path's wire type.
        trade["limit_price"] = Decimal(str(limit_price))

        ctx = exec_context_label(is_backtest=account_name == "Backtest", ibkr_mode=self._ibkr_mode)
        log_info(
            f"TradePendingEvent: {ctx} {ticker} {direction} at ${limit_price}",
            "🔜",
        )

        # Log to trade_logs
        pending_logger = self._trade_logger
        pending_context_time = simulation_timestamp or datetime.now(pytz.UTC)
        await pending_logger.log(
            trade["id"],
            f"PENDING: limit {direction} @ ${limit_price:.2f}",
            pending_context_time,
        )

        # First publish gives the FE immediate visibility even if broker
        # placement is slow. Skipped during backtest replay to keep noise down.
        is_backtest = account_name == "Backtest"
        if not is_backtest:
            await get_event_bus().publish(
                "TradePendingEvent",
                TradePendingEvent(
                    trade=trade,
                    timestamp=simulation_timestamp or datetime.now(pytz.UTC),
                    time_context=time_context,
                    alert_source=alert.get("source"),
                ),
            )

        if backtest_run_id is not None:
            return trade

        # Live mode places a real LMT at IBKR. Any failure cancels the row and
        # raises — never silently fall back to Keryx-only tracking, which would
        # leave the user thinking they have a working order at the broker.
        refreshed = await self._submit_limit_bracket_for_trade(
            trade,
            limit_price=float(limit_price),
            exit_settings=exit_settings,
        )

        log_info(
            f"Manual pending placed at IBKR: trade={str(trade['id'])[:8]} limit=${limit_price:.2f}"
        )

        await get_event_bus().publish(
            "TradePendingEvent",
            TradePendingEvent(
                trade=refreshed,
                timestamp=simulation_timestamp or datetime.now(pytz.UTC),
                time_context=time_context,
                alert_source=alert.get("source"),
            ),
        )

        return refreshed

    async def open_manual_trade(
        self,
        ticker: str,
        direction: str,
        price: float,
        targets: Optional[list[TargetDict]] = None,
        price_stop_loss: Optional[float] = None,
        stop_level: Optional[str] = None,
        quantity_override: Optional[int] = None,
    ) -> TradeRow:
        """
        Open a manual trade without an alert.

        This is a simplified entry point for manually-opened trades that bypasses
        the alert qualification pipeline. Exit settings are built from explicit
        parameters rather than profile configuration.

        Args:
            ticker: Ticker symbol (e.g., "MES", "SPX")
            direction: Trade direction ("long"/"bullish" or "short"/"bearish")
            price: Entry price (for reference, actual entry uses current market price)
            targets: Tiered take profit targets [{points, quantity, level}]
            price_stop_loss: Explicit stop loss price

        Returns:
            Trade dict with trade details
        """
        # Normalize direction
        if direction == "long":
            direction = "bullish"
        elif direction == "short":
            direction = "bearish"

        # Build alert-like dict for _create_trade
        alert: ParsedTradeAlertDict = {
            "ticker": ticker,
            "direction": direction,
            "price": Decimal(str(price)),
        }

        # Build resolved exit_settings from explicit params
        exit_settings_dict: ExitSettingsDict = {}

        if price_stop_loss is not None:
            sl_dict = StopLossSettingsDict(price=price_stop_loss)
            if stop_level:
                sl_dict["level"] = stop_level
                # Look up zone TVID for FVG boundary stops
                if stop_level.startswith("fvg_"):
                    zones = [
                        cast(ZoneLikeDict, dict(z))
                        for z in await self.repos.zones.get_current_zones(ticker)
                    ]
                    tvid = lookup_zone_tvid(stop_level, price_stop_loss, zones)
                    if tvid:
                        sl_dict["tvid"] = tvid
            exit_settings_dict["stop_loss"] = sl_dict
        if targets is not None:
            # Convert manual targets to unified format
            unified: list[TargetDict] = [
                TargetDict(
                    points=t["points"],
                    quantity=t["quantity"],
                    level=t.get("level", "custom"),
                    origin="manual",
                    status="pending",
                )
                for t in targets
            ]
            unified.sort(key=lambda x: x["points"])
            exit_settings_dict["targets"] = unified

        # If no exit settings specified, resolve from active profile
        exit_settings_resolved: Optional[ExitSettingsDict] = (
            exit_settings_dict if exit_settings_dict else None
        )
        if not exit_settings_resolved:
            active_profile = await self.repos.trading_profiles.get_active()
            if not active_profile:
                raise ValueError("No active trading profile configured")
            profile_name = active_profile["name"]
        else:
            profile_name = None

        # Create the trade (no alert_id, no qualification)
        trade = await self._create_trade(
            alert_id=None,
            alert=alert,
            trade_alert_qualification_id=None,
            qualification_tags=["manual"],
            ticker=ticker,
            exit_settings_config=exit_settings_resolved,
            profile_name=profile_name,
            quantity_override=quantity_override,
        )

        return trade

    async def close_trade(
        self,
        trade_id: UUID,
        exit_price: float,
        reason: str,
        closed_at: Optional[datetime] = None,
        time_context: Optional[TimeContext] = None,
        closed_by_ref: Optional[str] = None,
    ) -> Optional[TradeRow]:
        """
        Close an existing trade.

        For IBKR PAPER/LIVE trades with broker-placed entry: enters 'closing' state
        and waits for fill confirmation (finalize_close). For SIM/backtest: closes
        immediately via _execute_close.

        Args:
            trade_id: ID of trade to close
            exit_price: Price at which trade was closed
            reason: Exit reason (e.g., "price_target", "stop_loss", "manual")
            closed_at: When trade was closed (default: now)
            time_context: For backtesting/simulation
            closed_by_ref: Reference to what caused this exit (e.g. "trade:{id}" or "alert:{id}").

        Returns:
            Updated trade dict (status='closed' for immediate, 'closing' for deferred)
        """
        # Debug: Log what timestamp we're using
        log_debug(
            f"close_trade: time_context={time_context is not None}, "
            f"current_time={time_context.current_time if time_context else None}"
        )

        trade = await self.trade_repo.get_trade_by_id(trade_id)
        if not trade:
            log_error(f"Cannot close trade: trade {trade_id} not found")
            raise ValueError(f"Trade {trade_id} not found")

        # IBKR broker path: PAPER/LIVE with broker-placed entry
        if (
            self._ibkr
            and self._ibkr.is_connected()
            and not trade.get("backtest_run_id")
            and await self.trade_repo.trade_has_brackets(trade_id)
        ):
            # Enter closing state BEFORE placing exit order to avoid race condition
            # where fill arrives before status is set to 'closing'. Post-migration
            # 145: set_closing only flips status; the 'when' / 'why' live on the
            # keryx_orders exit-leg row inserted by the close path.
            await self.trade_repo.set_closing(trade_id)

            exit_success = await self._cancel_broker_orders_for_trade(trade, reason=reason)
            if not exit_success:
                await self.trade_repo.revert_closing(trade_id)
                log_warning(
                    f"Broker exit failed for trade {trade_id} — "
                    f"reverted to open for retry on next tick"
                )
                return None

            trade_closing = await self.trade_repo.get_trade_by_id(trade_id)
            log_info(
                f"Trade {str(trade_id)[:8]} entering closing state — "
                f"awaiting IBKR fill confirmation (reason={reason})"
            )
            return trade_closing

        # SIM / backtest / no IBKR entry: close immediately
        return await self._execute_close(
            trade, exit_price, reason, time_context, closed_at, closed_by_ref=closed_by_ref
        )

    async def close_from_existing_exits(self, trade_id: UUID) -> Optional[TradeRow]:
        """Finalize a race-stuck trade from existing ``trade_exits`` rows.

        Defense-in-depth recovery for two shapes that leave a trade un-finalized
        despite its slices already being booked (``SUM(trade_exits.quantity) >=
        initial_quantity``):
          * ``status='open'`` — the bookkeeping race that left trade 3645652c at
            remaining_quantity=1 on 2026-05-08 (the atomic decrement in
            migration 144 prevents that specific race; this catches regressions).
          * ``status='closing'`` — a bracket-native close (no order_role='exit'
            leg) wedged because finalize never landed: closure_ready may be
            false from a missed terminal Cancelled event (PendingCancel mirror
            leg), and the executions-ledger recovery path can't key off a
            non-existent exit leg. This finalizes straight from the booked
            exits, bypassing closure_ready entirely (the 2026-05-30 class).

        No new exit row is written — partial closes are already recorded.
        Cancels any alive protective orders, forces remaining_quantity to 0,
        and finalizes from VWAP of the existing exits.

        Returns the closed trade row on success, None when no recovery is
        warranted (already terminal, no exits, sum < initial).
        """
        trade = await self.trade_repo.get_trade_by_id(trade_id)
        if not trade or trade.get("status") not in ("open", "closing"):
            return None

        initial_qty = int(trade.get("initial_quantity") or 0)
        exits = await self.trade_repo.get_exits_for_trade(trade_id)
        exits_sum = int(sum(int(e.get("quantity") or 0) for e in exits))
        if initial_qty <= 0 or exits_sum < initial_qty:
            return None

        if self.bracket is not None:
            cancel_ok = await self.bracket.cancel_protective_orders(trade)
            if not cancel_ok:
                log_error(
                    f"close_from_existing_exits: failed to cancel protective orders "
                    f"for trade {trade_id} — leaving trade open for next reconciler poll"
                )
                return None

        # Drain remaining_quantity to 0 atomically so _execute_close skips
        # the final-exit-row insert (the rows are already in trade_exits).
        current_remaining = int(trade.get("remaining_quantity") or 0)
        if current_remaining > 0:
            zeroed = await self.trade_repo.decrement_remaining_quantity(trade_id, current_remaining)
            if zeroed is None:
                # Concurrent finalize won the race — recovery isn't needed.
                return None

        notional = sum(
            float(e.get("quantity") or 0) * float(e.get("exit_price") or 0) for e in exits
        )
        total_qty = float(exits_sum)
        exit_price = notional / total_qty if total_qty > 0 else float(trade.get("entry_price") or 0)
        closed_at = max((e.get("closed_at") for e in exits if e.get("closed_at")), default=None)

        log_info(
            f"close_from_existing_exits: finalizing race-stuck trade {str(trade_id)[:8]} "
            f"from {len(exits)} existing exit row(s), VWAP=${exit_price:.2f}"
        )

        fresh = await self.trade_repo.get_trade_by_id(trade_id)
        if fresh is None:
            return None
        result = await self._execute_close(
            fresh,
            exit_price,
            "race_stuck_recovery",
            closed_at=closed_at,
            closed_by_ref="reconciler:race-stuck-recovery",
        )

        if result:
            event = TradeClosedEvent(
                trade=result,
                exit_reason="race_stuck_recovery",
                timestamp=datetime.now(pytz.UTC),
            )
            await get_event_bus().publish("TradeClosedEvent", event)

        return result

    async def close_from_manual_fills(
        self,
        trade_id: UUID,
        fills: list[IbkrExecutionRow],
    ) -> Optional[TradeRow]:
        """Auto-close a trade using fills from a manual IBKR-side flatten.

        Distinct from `close_trade` (which places a closing order at the broker)
        and `finalize_close` (which expects the trade to already be in 'closing'):
        here the position is already flat at IBKR via a non-Keryx-issued order,
        so we cancel the stale bracket children, claim the fills, and finalize.

        Race guard: re-fetches under status='open'. If a concurrent TP fill or
        another auto-close attempt has already moved the trade, bail cleanly
        without writing.
        """
        if not fills:
            log_warning(f"close_from_manual_fills: no fills provided for trade {trade_id}")
            return None

        trade = await self.trade_repo.get_trade_by_id(trade_id)
        if not trade or trade.get("status") != "open":
            log_info(
                f"close_from_manual_fills: trade {trade_id} not in 'open' state "
                f"(status={trade.get('status') if trade else 'not found'}) — bailing"
            )
            return None

        if self.bracket is not None:
            cancel_ok = await self.bracket.cancel_protective_orders(trade)
            if not cancel_ok:
                log_error(
                    f"close_from_manual_fills: failed to cancel protective orders "
                    f"for trade {trade_id} — leaving trade open for next reconciler poll"
                )
                return None

        fill_ids = [f["id"] for f in fills]
        claimed = await self.repos.ibkr_executions.attribute_fills_to_trade(trade_id, fill_ids)
        if claimed != len(fill_ids):
            log_error(
                f"close_from_manual_fills: attributed {claimed}/{len(fill_ids)} fills "
                f"for trade {trade_id} — another path may have claimed them. Bailing."
            )
            return None

        total_qty = sum(float(f["quantity"]) for f in fills)
        notional = sum(float(f["quantity"]) * float(f["price"]) for f in fills)
        if total_qty <= 0:
            log_error(f"close_from_manual_fills: zero qty across fills for trade {trade_id}")
            return None
        exit_price = notional / total_qty
        closed_at = max(f["executed_at"] for f in fills)

        log_info(
            f"close_from_manual_fills: closing trade {str(trade_id)[:8]} from "
            f"{len(fills)} manual fill(s), VWAP=${exit_price:.2f}, "
            f"closed_at={closed_at.isoformat()}"
        )

        result = await self._execute_close(
            trade,
            exit_price,
            "manual_intervention",
            closed_at=closed_at,
            closed_by_ref="reconciler:auto-close",
        )

        if result:
            event = TradeClosedEvent(
                trade=result,
                exit_reason="manual_intervention",
                timestamp=datetime.now(pytz.UTC),
            )
            await get_event_bus().publish("TradeClosedEvent", event)

        return result

    async def _resolve_close_reason(self, trade_id: UUID) -> str:
        """Return the aggregate close-trigger reason for the trade-level log + event.

        Resolution order:
        1. **Path-3** Keryx-initiated closes (`_send_market_exit`) insert a
           single `order_role='exit'` keryx_orders row whose `exit_reason`
           carries the trigger (`eod_close`, `operator_close`, ...). Prefer it.
        2. **Path-1/2** native bracket closes have no exit leg — the reason
           lives on the per-slice `trade_exits` rows (sourced from the filled
           bracket leg's `keryx_orders.exit_reason`). If every booked slice
           shares one reason, use it (paired stop-out → `tighten_on_in_profit`);
           if they diverge (one TP + one SL on opposite brackets), `"mixed"`.
        3. `"unknown"` only when there is neither an exit leg nor any booked
           slice — a finalize that genuinely bypassed every labelled path.

        Mirrors `_aggregate_close_exit_reason` on the TTS side (price_subscriber).
        """
        legs = await self._keryx_orders_repo.get_for_trade(trade_id)
        for leg in legs:
            if leg.get("order_role") == "exit" and leg.get("exit_reason"):
                return str(leg["exit_reason"])

        reasons = await self.trade_repo.get_distinct_exit_reasons(trade_id)
        if not reasons:
            return "unknown"
        if len(reasons) == 1:
            return reasons[0]
        return "mixed"

    async def _finalize_if_ready(
        self,
        trade_id: UUID,
        fallback_exit_price: float,
        closed_at: Optional[datetime] = None,
    ) -> Optional[TradeRow]:
        """Gate finalize on closure_ready; delegate to finalize_close when true.

        Idempotent — safe to call from any event-handler / poll context.
        Backtest and trades that never reached IBKR bypass the gate (there
        is no broker side to wait for). VWAP comes from trade_exits so the
        trade-level exit_price reflects all bracket fills, not just the
        last one; fallback_exit_price covers the no-exits-yet edge case.

        ``closed_at`` carries the simulation clock when this finalize is
        driven by a backtest/SIM partial close (no broker fill). Live IBKR
        fill handlers leave it None — there the fill just happened, so
        ``now()`` is the correct close time.
        """
        trade = await self.trade_repo.get_trade_by_id(trade_id)
        if trade is None or trade.get("status") in ("closed", "cancelled"):
            return None

        is_live_ibkr = (
            not trade.get("backtest_run_id")
            and self._ibkr is not None
            and self._ibkr.is_connected()
        )
        if is_live_ibkr and not await self.trade_repo.closure_ready(trade_id):
            return None

        exits = await self.trade_repo.get_exits_for_trade(trade_id)
        total_qty = float(sum(float(e.get("quantity") or 0) for e in exits))
        if total_qty > 0:
            notional = sum(
                float(e.get("quantity") or 0) * float(e.get("exit_price") or 0) for e in exits
            )
            exit_price = notional / total_qty
        elif fallback_exit_price and fallback_exit_price > 0:
            exit_price = fallback_exit_price
        else:
            # This closure hook fired from a cancelled bracket leg, which never
            # filled — its avg_fill_price is NULL, so the terminal-status
            # callback passes fallback 0.0. Pricing the close from that wrote
            # $0.00 exit rows (trade d4c5bc3e, 2026-05-22: four phantom rows at
            # -29581 pts). Defer: the fill-side finalize_close prices the close
            # from the real exit execution; if that path is missed entirely, the
            # stuck-closing reconciler computes the VWAP and finalizes directly.
            log_debug(
                f"_finalize_if_ready: deferring finalize for trade {trade_id} — no "
                f"priced exit rows and fallback price non-positive "
                f"({fallback_exit_price}); awaiting fill-side finalize."
            )
            return None

        return await self.finalize_close(trade_id, exit_price, closed_at=closed_at)

    async def finalize_close(
        self,
        trade_id: UUID,
        fill_price: float,
        closed_at: Optional[datetime] = None,
    ) -> Optional[TradeRow]:
        """
        Complete a trade close after IBKR fill confirmation.

        Called by IBKREventService when the exit order is fully filled.
        Resolves the close reason from the keryx_orders exit-leg's
        `exit_reason` column (populated by _send_market_exit at placement)
        and delegates to _execute_close.

        Serialized per trade via _get_finalize_lock so the several concurrent
        finalize triggers for one exit fill (fill callback + per-leg terminal
        closure hooks) cannot each write a trade_exits row. The first holder
        closes the trade; the rest re-read status='closed' inside
        _finalize_close_impl and bail.

        Args:
            trade_id: ID of the closing trade
            fill_price: IBKR volume-weighted average fill price

        Returns:
            Closed trade dict, or None if trade not in closing state
        """
        async with _get_finalize_lock(trade_id):
            return await self._finalize_close_impl(trade_id, fill_price, closed_at=closed_at)

    async def _finalize_close_impl(
        self,
        trade_id: UUID,
        fill_price: float,
        closed_at: Optional[datetime] = None,
    ) -> Optional[TradeRow]:
        trade = await self.trade_repo.get_trade_by_id(trade_id)
        if not trade:
            log_warning(f"finalize_close: trade {trade_id} not found")
            return None
        status = trade.get("status")
        if status in ("closed", "cancelled"):
            log_debug(
                f"finalize_close: trade {trade_id} already {status} "
                f"(idempotent finalize loser under lock); skipping"
            )
            return None
        if status not in ("closing", "open"):
            log_warning(
                f"finalize_close: trade {trade_id} not in closing/open state (status={status})"
            )
            return None

        # B1 fail-loud is a PATH-3 concern. Only a Keryx-initiated MKT exit sets
        # status='closing' — atomically with the order_role='exit' INSERT (see
        # TradeRepository.set_closing) — so only there is an exit leg expected. A
        # bracket close (Path 1/2) reaches finalize_close via the cancel-side
        # _finalize_if_ready hook (exits-sequence.puml, closure-check site 2),
        # which can fire with remaining>0 before the fill-side booking drains it:
        # status is still 'open' and no exit leg exists or is expected. Both cases
        # return None — never write a NULL-ibkr_exit_order_id row. Only a genuine
        # Path-3 miss (status='closing', no exit leg — the 884fc701 class) pages;
        # the fill-side finalize + 5s stuck-closing poll complete a deferred
        # bracket close. (Path 1/2 reaching here with remaining=0 skips this whole
        # block; non-IBKR trades skip too — no broker linkage, no expected leg.)
        remaining_at_finalize = int(trade.get("remaining_quantity") or 0)
        if remaining_at_finalize > 0 and not trade.get("backtest_run_id"):
            legs = await self._keryx_orders_repo.get_for_trade(trade_id)
            is_ibkr_bound = any(isinstance(leg.get("ibkr_order_id"), int) for leg in legs)
            has_exit_leg = any(
                leg.get("order_role") == "exit" and isinstance(leg.get("ibkr_order_id"), int)
                for leg in legs
            )
            if is_ibkr_bound and not has_exit_leg:
                if trade.get("status") == "closing":
                    log_error(
                        f"finalize_close: IBKR-bound trade {trade_id} reached Path-3 "
                        f"finalize (remaining={remaining_at_finalize}) without an "
                        f"order_role='exit' keryx_orders leg. _send_market_exit did "
                        f"not record its intent row. Refusing to write trade_exits "
                        f"with NULL ibkr_exit_order_id; stuck-closing reconciler "
                        f"will retry once the leg lands."
                    )
                    try:
                        from services.pushover_service import send_push

                        await send_push(
                            title="Trade close blocked: missing IBKR exit leg",
                            message=(
                                f"Trade {str(trade_id)[:8]}: Path-3 finalize without "
                                f"keryx_orders exit leg. Check _send_market_exit logs."
                            ),
                            channel="trades",
                            priority=1,
                        )
                    except Exception as e:  # noqa: BLE001 — push failure must not propagate
                        log_error(f"finalize_close: push notification failed: {e}")
                else:
                    log_debug(
                        f"finalize_close: deferring bracket-close finalize for trade "
                        f"{trade_id} (status={trade.get('status')}, "
                        f"remaining={remaining_at_finalize}) — cancel-side closure hook "
                        f"ran before the fill-side booking drained remaining; the "
                        f"fill-side finalize / stuck-closing poll completes it."
                    )
                return None

            # TOCTOU guard: an exit leg now exists, but _finalize_if_ready may
            # have cleared its closure_ready gate a moment earlier — before
            # _send_market_exit inserted this leg — when the just-cancelled
            # bracket children were all terminal and no exit leg existed yet. If
            # the exit MKT is still live (bracket not closure-ready now), the
            # position isn't flat; finalizing here would close the trade at the
            # prior partial-exit VWAP and orphan the in-flight MKT exit (the
            # 2026-06-04 manual-close-after-partial race). Re-assert the gate and
            # defer — the fill-side finalize completes it when the MKT fills.
            if is_ibkr_bound and not await self.trade_repo.closure_ready(trade_id):
                log_debug(
                    f"finalize_close: deferring trade {trade_id} — exit leg present but "
                    f"bracket not closure-ready (MKT exit in flight); awaiting fill."
                )
                return None

        reason = await self._resolve_close_reason(trade_id)
        result = await self._execute_close(trade, fill_price, reason, closed_at=closed_at)

        if result:
            # Publish TradeClosedEvent (deferred from close_trade)
            event = TradeClosedEvent(
                trade=result,
                exit_reason=reason,
                timestamp=datetime.now(pytz.UTC),
            )
            await get_event_bus().publish("TradeClosedEvent", event)
            log_info(
                f"Trade {str(trade_id)[:8]} finalized via IBKR fill @ {fill_price:.2f} "
                f"(reason={reason})"
            )

        return result

    async def _handle_bracket_exit_fill(
        self,
        *,
        kind: Literal["tp", "sl"],
        trade_id: UUID,
        fill_price: float,
        order_id: str,
        slice_qty: int,
        is_final: bool,
    ) -> None:
        """Per-bracket exit fill handler shared by handle_tp_fill / handle_sl_fill.

        Both legs do identical bookkeeping when their bracket fills at IBKR:
        atomic decrement of remaining_quantity, insert a trade_exits row,
        CAS the bracket from 'open' to 'closed', publish a partial-close
        event. The only meaningful divergence is exit_reason — TP needs to
        resolve the target's level (``tp:{level}``); SL is the constant
        ``"stop_loss"``.

        CRITICAL: this method MUST NOT send any market orders or call
        close_trade. IBKR has already done the broker-side close via native
        bracket cleanup. Sending a market order on top would over-close —
        the 2026-05-08 trade 3dc801cd naked-short incident.
        """
        log_prefix = f"handle_{kind}_fill"

        # A native bracket SL/TP fill is broker truth — the position closed at
        # IBKR. Book it whether the trade is 'open' or transiently 'closing'
        # (a Keryx-initiated Path-3 close racing the same tick flips status to
        # 'closing'). Refusing to book during 'closing' dropped the second of
        # two simultaneous stop fills in the 2026-06-16 trade 3fe0c2c8 incident,
        # leaving remaining stuck and the trade unable to finalize. The
        # per-orderId idempotency check below still prevents double-booking.
        trade = await self.trade_repo.get_trade_by_id(trade_id)
        if not trade or trade.get("status") not in ("open", "closing"):
            log_warning(
                f"{log_prefix}: trade {trade_id} not open/closing "
                f"(status={trade.get('status') if trade else 'not found'})"
            )
            return

        try:
            order_id_int = int(order_id)
        except (TypeError, ValueError):
            log_warning(f"{log_prefix}: non-numeric order_id={order_id!r}; skipping")
            return
        bracket = await self.trade_repo.find_bracket_by_order_id(order_id_int)
        if bracket is None or bracket.get("trade_id") != trade_id:
            log_warning(f"{log_prefix}: no bracket for order {order_id} on trade {trade_id}")
            return

        # Idempotency: a sibling fill, the safety-net poll, or a reconnect
        # sync could re-enter this handler for the same orderId. Pre-145 the
        # check was against a Keryx-owned bracket_state column; post-145 the
        # bracket's state is derived from broker truth, which is already
        # 'closed' the moment IBKR reports the SL/TP Filled — i.e. before
        # this handler does its bookkeeping. The right Keryx-side signal is
        # the trade_exits row: it's written by partial_close_trade below
        # tagged with this orderId, so a second invocation sees it and bails.
        existing_exit = await self.trade_repo.find_trade_exit_by_order_id(trade_id, order_id_int)
        if existing_exit is not None:
            log_info(
                f"{log_prefix}: trade_exits row already booked for orderId={order_id} "
                f"(exit_id={existing_exit['id']}) — skipping (idempotent re-entry)"
            )
            return

        # Read the per-leg exit_reason from the keryx_orders column populated
        # at placement / stop-management modify (Phase 3 Chunk 2). Pre-Chunk-2
        # trades have NULL — fall back to computing from exit_settings (TP) or
        # the static label (SL). Once those trades close out, the fallback is
        # vestigial and can be removed.
        keryx_leg = await self._keryx_orders_repo.get_by_ibkr_order_id(order_id_int)
        exit_reason = (keryx_leg.get("exit_reason") if keryx_leg else None) or (
            _legacy_compute_exit_reason(kind, bracket, trade)
        )

        # TP-only: see `_tp_attribution.resolve_tp_fill_label`. The placement
        # intent label is passed so fixed-point TPs (tp:fixed_tp1/2, remainder)
        # pass through unchanged instead of being snapped to a nearby level.
        if kind == "tp":
            ticker_for_levels = str(trade.get("ticker") or "")
            if ticker_for_levels:
                opened_at = trade.get("opened_at")
                trading_date = (
                    trading_date_for(opened_at) if isinstance(opened_at, datetime) else today_pt()
                )
                exit_reason = await resolve_tp_fill_label(
                    self.repos.levels,
                    ticker_for_levels,
                    trading_date,
                    fill_price,
                    intent_label=exit_reason,
                )

        # Cap at remaining to handle bracket over-fills gracefully (e.g. a
        # native parent-id bracket that resized a child to parent qty).
        remaining_now = trade.get("remaining_quantity")
        if remaining_now is None:
            remaining_now = trade.get("initial_quantity", 0)
        effective_qty = min(int(slice_qty), int(remaining_now))
        if effective_qty <= 0:
            log_warning(
                f"{log_prefix}: trade {trade_id} order {order_id} slice={slice_qty} "
                f"but remaining={remaining_now} — skipping (likely over-fill)"
            )
            return

        try:
            partial_result = await self.partial_close_trade(
                trade_id=trade_id,
                quantity=effective_qty,
                exit_price=fill_price,
                exit_reason=exit_reason,
                level_tvid=None,
                ibkr_exit_order_id=order_id_int,
            )
        except PartialCloseRaceLostError:
            # Sibling fill (or another partial-close path) won the decrement
            # race. Per-bracket state is derived from the order rows, so
            # there's no column write needed here — IBKR has cancelled the
            # sibling leg via native cleanup, and the next
            # derive_state_for_bracket call will return 'closed'.
            log_warning(
                f"{log_prefix}: trade {trade_id} order {order_id} lost partial-close "
                f"race (slice={effective_qty}); skipping event"
            )
            return

        # No per-bracket column write — state derivation reads the order rows.

        # Publish partial-close event. When remaining=0 partial_close_trade
        # may have triggered finalize via _finalize_if_ready; TradeClosedEvent
        # only fires once closure_ready is true (all bracket legs terminal
        # at IBKR). The partial-close event always fires.
        event = TradePartialCloseEvent(
            trade_id=str(trade_id),
            ticker=str(trade.get("contract_ticker") or trade.get("ticker", "")),
            direction=trade.get("direction", ""),
            quantity=effective_qty,
            remaining_quantity=partial_result["remaining_quantity"],
            exit_price=fill_price,
            exit_reason=exit_reason,
            pnl_points=partial_result["pnl_points"],
            pnl_dollars=partial_result["pnl_dollars"],
            timestamp=datetime.now(pytz.UTC),
            time_context=None,
        )
        await get_event_bus().publish("TradePartialCloseEvent", event)

    async def handle_tp_fill(
        self,
        trade_id: UUID,
        fill_price: float,
        order_id: str,
        slice_qty: int,
        is_final: bool = True,
    ) -> None:
        """Handle a TP limit order fill slice from IBKR.

        Called per-slice by IBKREventService. Delegates to
        ``_handle_bracket_exit_fill(kind="tp")`` for the shared
        per-bracket bookkeeping path.
        """
        await self._handle_bracket_exit_fill(
            kind="tp",
            trade_id=trade_id,
            fill_price=fill_price,
            order_id=order_id,
            slice_qty=slice_qty,
            is_final=is_final,
        )

    async def handle_sl_fill(
        self,
        trade_id: UUID,
        fill_price: float,
        order_id: str,
        slice_qty: int,
        is_final: bool = True,
    ) -> None:
        """Handle a per-bracket stop-loss fill from IBKR.

        Symmetric to handle_tp_fill — when IBKR's native bracket SL fires,
        IBKR closes that bracket's chunk and auto-cancels the sibling TP.
        Keryx's job is bookkeeping ONLY: see _handle_bracket_exit_fill.

        CRITICAL: must NOT send market orders or call close_trade. The
        2026-05-08 trade 3dc801cd naked-short incident was caused by the
        legacy SL-fill path doing exactly that. The structural-invariant
        tests in test_bracket_invariants.py verify this stays bookkeeping-only.
        """
        await self._handle_bracket_exit_fill(
            kind="sl",
            trade_id=trade_id,
            fill_price=fill_price,
            order_id=order_id,
            slice_qty=slice_qty,
            is_final=is_final,
        )

    async def handle_manual_close_fill(
        self,
        trade_id: UUID,
        fill_price: float,
        slice_qty: int,
        ibkr_order_id: int,
    ) -> None:
        """Handle a manual close fill from the IBKR mobile/desktop app.

        A user-placed exit at IBKR doesn't carry a Keryx orderRef, so the
        primary order-id resolver returns None and eager attribution maps
        the fill to a trade by ticker + closing-side + qty. This handler
        propagates the manual action into Keryx state:

          - Decrement remaining_quantity atomically (via partial_close_trade).
          - Insert a trade_exits row at the manual fill price.
          - Pick brackets in FIFO target_index order to "consume" the fill
            quantity. For each consumed bracket: cancel its still-live
            SL+TP at IBKR (manual fills don't trigger IBKR's bracket
            cascade), CAS the bracket state to closed.
          - Publish TradePartialCloseEvent so the trade card and downstream
            consumers see the change live.

        Bracket selection is FIFO (lowest non-terminal target_index first).
        For a typical 2-bracket trade this means we cancel bracket 0's
        protective orders first, keeping the runner-side TP on bracket 1.

        Skips silently for backtest trades, non-open trades, or zero-qty
        fills. Race losses against a concurrent automated close raise
        PartialCloseRaceLostError, which is swallowed.
        """
        trade = await self.trade_repo.get_trade_by_id(trade_id)
        if trade is None:
            log_warning(f"handle_manual_close_fill: trade {trade_id} not found")
            return
        if trade.get("status") != "open":
            log_info(
                f"handle_manual_close_fill: trade {trade_id} status="
                f"{trade.get('status')!r}, skipping (already closing/closed)"
            )
            return
        if trade.get("backtest_run_id") is not None:
            return

        remaining_now = int(trade.get("remaining_quantity") or 0)
        if remaining_now <= 0:
            log_info(f"handle_manual_close_fill: trade {trade_id} remaining=0, skipping")
            return
        effective_qty = min(int(slice_qty), remaining_now)
        if effective_qty <= 0:
            return

        brackets = await self.trade_repo.get_brackets_for_trade(trade_id)
        if self.bracket is None:
            log_warning(
                "handle_manual_close_fill: BracketController not wired; cannot derive bracket state"
            )
            return
        live_brackets_unsorted: list[BracketRow] = []
        for b in brackets:
            if int(b.get("quantity") or 0) <= 0:
                continue
            state = await self.bracket.derive_state_for_bracket(b)
            if state not in TERMINAL_STATES:
                live_brackets_unsorted.append(b)
        live_brackets = sorted(
            live_brackets_unsorted,
            key=lambda b: int(b.get("tp_rank") or 0),
        )
        if not live_brackets:
            log_warning(
                f"handle_manual_close_fill: trade {trade_id} has no live brackets; "
                f"skipping bracket-level cleanup but will still attempt partial close"
            )

        # Walk live brackets FIFO to consume effective_qty. Each bracket
        # consumed gets its protective orders cancelled and its state CAS'd
        # to closed.
        #
        # Slice-alignment requirement: a manual fill can only consume whole
        # brackets. If a bracket's quantity exceeds the remaining slice we
        # would otherwise over-consume — cancelling SL+TP on contracts the
        # user still holds at IBKR, leaving a naked fragment until the
        # reconciler catches up. Hard-fail and skip bracket cleanup; let the
        # reconciler surface the misalignment as an issue. The legacy code
        # consumed the full bracket regardless of size.
        consumed: list[BracketRow] = []
        consumed_qty = 0
        for b in live_brackets:
            if consumed_qty >= effective_qty:
                break
            bqty = int(b.get("quantity") or 0)
            if consumed_qty + bqty > effective_qty:
                log_error(
                    f"handle_manual_close_fill: trade {trade_id} bracket "
                    f"id={b.get('id')} qty={bqty} exceeds remaining slice "
                    f"({effective_qty - consumed_qty}). Manual fill does not "
                    f"align to bracket boundaries; aborting bracket-level "
                    f"cleanup to avoid over-cancelling protective orders. "
                    f"Reconciler will surface the divergence."
                )
                break
            consumed.append(b)
            consumed_qty += bqty

        try:
            # B1 (pre-Chunk-5): this path stored NULL ibkr_exit_order_id,
            # masking phantom-exit rows; the orderId thread-through is the fix.
            partial_result = await self.partial_close_trade(
                trade_id=trade_id,
                quantity=effective_qty,
                exit_price=fill_price,
                exit_reason="manual_ibkr_app",
                ibkr_exit_order_id=ibkr_order_id,
            )
        except PartialCloseRaceLostError:
            log_warning(
                f"handle_manual_close_fill: trade {trade_id} lost partial-close race "
                f"(slice={effective_qty}); manual fill stored, no Keryx state change"
            )
            return

        # Cancel each consumed bracket's protective orders at IBKR. Manual
        # fills don't trigger IBKR's bracket cascade — without this, the
        # SL+TP for a contract you no longer own stay live and can fire
        # later, creating an unintended fresh position.
        if self._ibkr is not None and self._ibkr.is_connected():
            for b in consumed:
                for oid_key, oid in (
                    ("ibkr_stop_order_id", b.get("ibkr_stop_order_id")),
                    ("ibkr_tp_order_id", b.get("ibkr_tp_order_id")),
                ):
                    if not oid:
                        continue
                    try:
                        await self._ibkr.cancel_order(int(oid))
                    except Exception as e:  # noqa: BLE001 — best effort
                        log_warning(
                            f"handle_manual_close_fill: cancel {oid_key}={oid} on trade "
                            f"{trade_id} failed: {e}"
                        )
        # Per-bracket state is now derived from order rows — no write needed.

        ticker = trade.get("ticker", "")
        display_ticker = trade.get("contract_ticker") or ticker
        remaining = partial_result["remaining_quantity"]
        pnl_dollars = partial_result["pnl_dollars"]
        log_info(
            f"MANUAL CLOSE FROM IBKR APP: trade {str(trade_id)[:8]} {display_ticker} "
            f"qty={effective_qty}/{remaining_now} @ ${fill_price:.2f} "
            f"(P&L ${pnl_dollars:+.0f}, remaining={remaining})",
            "📱",
        )

        try:
            from services.pushover_service import send_push

            await send_push(
                "Manual close from IBKR app",
                f"{display_ticker} qty={effective_qty} @ ${fill_price:.2f} "
                f"(P&L ${pnl_dollars:+.0f}, remaining={remaining})",
                channel="trades",
            )
        except Exception as e:  # noqa: BLE001 — push is best-effort
            log_debug(f"handle_manual_close_fill: push notification failed: {e}")

        event = TradePartialCloseEvent(
            trade_id=str(trade_id),
            ticker=str(display_ticker),
            direction=trade.get("direction", ""),
            quantity=effective_qty,
            remaining_quantity=remaining,
            exit_price=fill_price,
            exit_reason="manual_ibkr_app",
            pnl_points=partial_result["pnl_points"],
            pnl_dollars=pnl_dollars,
            timestamp=datetime.now(pytz.UTC),
            time_context=None,
        )
        await get_event_bus().publish("TradePartialCloseEvent", event)

    async def _execute_close(
        self,
        trade: TradeRow,
        exit_price: float,
        reason: str,
        time_context: Optional[TimeContext] = None,
        closed_at: Optional[datetime] = None,
        closed_by_ref: Optional[str] = None,
    ) -> Optional[TradeRow]:
        """
        Finalize a trade close: calculate P&L, create exit record, update DB, log.

        Pure close logic used by both immediate close (SIM/backtest) and
        deferred close (IBKR fill confirmation via finalize_close).
        """
        trade_id = trade["id"]
        simulation_timestamp = time_context.current_time if time_context else closed_at

        # Fail loud instead of silently stamping wall-clock now() during a
        # simulation replay. A backtest-replay close MUST carry the simulation
        # clock (via time_context or closed_at); if neither is threaded, the
        # resulting closed_at would be the run's wall-clock time — the
        # 2026-05-18 regression. Scope to an ACTIVE replay (the bt trade cache
        # is only enabled while a backtest runs): an operator real-time close
        # of a leftover backtest trade (e.g. close-all) legitimately reaches
        # here with neither, and now() is the correct close time there.
        if trade.get("backtest_run_id") and simulation_timestamp is None:
            from repositories.trades import _bt_cache

            if _bt_cache is not None:
                raise ValueError(
                    f"_execute_close: backtest trade {trade_id} closed during replay "
                    f"with no simulation timestamp (time_context and closed_at both "
                    f"None) — would stamp wall-clock now(). A caller dropped the sim clock."
                )

        # Derive contract multiplier from ticker
        ticker = trade.get("ticker")
        if not ticker:
            raise ValueError(f"Trade {trade_id} missing required ticker field")
        contract_multiplier = get_contract_multiplier(ticker)

        exit_price_decimal = Decimal(str(exit_price))

        # Calculate P&L based on underlying price change
        entry_price = float(trade["entry_price"])
        exit_price_float = float(exit_price)
        direction = trade.get("direction", "bullish")
        # Use remaining_quantity for trades with partial exits, fall back to
        # initial_quantity. IMPORTANT: explicit None check because 0 is a valid
        # remaining_quantity (when partial_close_trade closes all remaining and
        # calls close_trade).
        remaining_qty = trade.get("remaining_quantity")
        quantity = int(
            remaining_qty if remaining_qty is not None else trade.get("initial_quantity", 1)
        )

        # Calculate P&L based on direction
        if direction in ("bullish", "long"):
            raw_pnl = exit_price_float - entry_price
        else:
            raw_pnl = entry_price - exit_price_float

        # P&L for the final exit (remaining contracts only)
        final_exit_pnl_dollars = Decimal(str(raw_pnl * contract_multiplier * quantity))

        # Get P&L from any partial exits and add to total
        partial_exits_pnl = await self.trade_repo.get_partial_exits_pnl(
            trade_id, contract_multiplier
        )
        pnl_dollars = final_exit_pnl_dollars + Decimal(str(partial_exits_pnl))

        # Record the final exit in trade_exits table (if there are contracts to close)
        # This ensures ALL exits appear in the exits breakdown, not just partial close exits
        if quantity > 0:
            context_time = simulation_timestamp or datetime.now(pytz.UTC)
            # The exit order id lives on the keryx_orders exit-leg
            # row (order_role='exit'). Look up the most-recent exit leg.
            final_exit_oid: int | None = None
            keryx_exit_legs = await self._keryx_orders_repo.get_for_trade(trade_id)
            for leg in keryx_exit_legs:
                if leg.get("order_role") == "exit" and leg.get("ibkr_order_id"):
                    candidate = leg.get("ibkr_order_id")
                    if isinstance(candidate, int):
                        final_exit_oid = candidate
            exit_data = PartialExitInput(
                trade_id=trade_id,
                quantity=quantity,
                exit_price=exit_price_float,
                exit_reason=reason,
                pnl_points=raw_pnl,
                closed_at=context_time,
                ibkr_exit_order_id=final_exit_oid,
                closed_by_ref=closed_by_ref,
            )
            await self.trade_repo.create_partial_exit(exit_data)

        # Compute pnl_points (weighted avg per contract across all exits)
        init_qty = trade.get("initial_quantity")
        initial_quantity = init_qty if init_qty is not None else 1
        divisor = contract_multiplier * initial_quantity
        pnl_points_value = float(pnl_dollars) / divisor if divisor else 0.0

        # Keep local derived values for logging/downstream injection
        pnl_pct = (pnl_points_value / entry_price * 100) if entry_price else 0.0

        # Update max drawdown if final P&L (in points) is worse than previous drawdown
        current_drawdown = float(trade.get("max_drawdown_pts") or 0)
        if raw_pnl < current_drawdown:
            max_drawdown_pts = raw_pnl
        else:
            max_drawdown_pts = current_drawdown

        # Ensure peak P&L (in points) is at least equal to final P&L for profitable trades
        current_peak = float(trade.get("peak_pnl_pts") or 0)
        if raw_pnl > current_peak:
            peak_pnl_pts = raw_pnl
        else:
            peak_pnl_pts = current_peak

        # Close trade via repository — stores only pnl_points (dollars/pct derived at read time)
        # Note: exit_reason is NOT written to trades table; it's in trade_exits.
        # We inject it into the returned dict below for downstream consumers.
        updated = await self.trade_repo.close_trade(
            trade_id,
            {
                "exit_price": exit_price_decimal,
                "pnl_points": Decimal(str(round(pnl_points_value, 2))),
                "max_drawdown_pts": Decimal(str(max_drawdown_pts)),
                "peak_pnl_pts": Decimal(str(peak_pnl_pts)),
                "closed_at": simulation_timestamp,
            },
        )

        # Sweep stale pending_since on this trade's legs. Exit MKT legs have
        # intended_price=NULL, which makes _maybe_clear_pending_on_confirmation
        # return early without clearing — pending_since persists until the
        # reconciler alerts on it. The trade is now closed; no leg should
        # still be "in flight." Idempotent.
        cleared = await self._keryx_orders_repo.clear_pending_for_trade(trade_id)
        if cleared > 0:
            log_debug(
                f"Cleared pending_since on {cleared} leg(s) for trade {str(trade_id)[:8]} on close"
            )

        ctx = exec_context_label(
            is_backtest=bool(trade.get("backtest_run_id")), ibkr_mode=self._ibkr_mode
        )
        ticker_val = trade.get("contract_ticker") or trade["ticker"]
        direction_val = trade.get("direction", "unknown")
        label = exit_label(reason)
        points = abs(float(exit_price) - float(trade["entry_price"]))
        pnl_sign = "+" if pnl_dollars >= 0 else "-"
        trade_id_short = str(trade_id)[:8]
        log_info(
            f"TradeClosedEvent: [{trade_id_short}] {ctx} {ticker_val} {direction_val}|{label}|"
            f"{pnl_sign}{points:.1f} pts|{pnl_sign}${abs(float(pnl_dollars)):.0f} {pnl_icon(pnl_pct > 0)}",
            "🏁",
        )

        # Log to trade_logs table for debugging
        context_time = simulation_timestamp or datetime.now(pytz.UTC)
        logger = self._trade_logger
        await logger.log_trade_closed(
            trade_id=trade_id,
            exit_price=exit_price_float,
            exit_reason=reason,
            pnl_pct=pnl_pct,
            context_time=context_time,
        )

        assert updated is not None, f"close_trade: trade {trade_id} not found after close"
        # Inject computed values into returned dict for downstream consumers (events, TTS, logging).
        # pnl_dollars and pnl_pct are derived from pnl_points — not stored in DB.
        result_dict = cast(dict[str, object], updated)
        result_dict["exit_reason"] = reason

        # Prefer broker truth when ibkr_executions.realized_pnl is fully resolved
        # for this trade — keeps TTS / push consistent with the dashboard's
        # ibkr_executions-sourced number. get_realized_pnl_for_trade returns None
        # while CommissionReports are still landing (reports lag fills by
        # seconds) AND when a closing fill's report was dropped, so a partial
        # dropout falls back to the derived value instead of a half-counted SUM.
        truth_pnl, fill_count = await self.repos.ibkr_executions.get_realized_pnl_for_trade(
            trade_id
        )
        if truth_pnl is not None and fill_count > 0:
            result_dict["pnl_dollars"] = Decimal(str(round(truth_pnl, 2)))
            result_dict["ibkr_fill_count"] = fill_count
            result_dict["ibkr_realized_pnl_dollars"] = Decimal(str(round(truth_pnl, 2)))
        else:
            result_dict["pnl_dollars"] = pnl_dollars
        result_dict["pnl_pct"] = Decimal(str(round(pnl_pct, 2)))
        return updated

    async def check_closing_timeouts(self, ticker: str) -> None:
        """Alert on trades stuck in closing state. Called from price subscriber.

        The "when did closing start?" timestamp lives on the
        keryx_orders exit-leg row as pending_since; pick the
        most recent exit leg per trade.
        """
        closing = await self.trade_repo.get_closing_trades(ticker)
        for trade in closing:
            trade_id = trade["id"]
            legs = await self._keryx_orders_repo.get_for_trade(trade_id)
            exit_starts = [
                leg.get("pending_since") for leg in legs if leg.get("order_role") == "exit"
            ]
            initiated = max(
                (ts for ts in exit_starts if isinstance(ts, datetime)),
                default=None,
            )
            if initiated is None:
                continue
            elapsed = (datetime.now(pytz.UTC) - initiated).total_seconds()
            if elapsed > 30 and trade_id not in _closing_alerted:
                _closing_alerted.add(trade_id)
                log_error(
                    f"Trade {trade_id} stuck in closing for {elapsed:.0f}s — "
                    f"manual intervention needed"
                )
                notify(
                    f"CRITICAL: Trade {str(trade_id)[:8]} exit fill not received "
                    f"after {elapsed:.0f}s"
                )
                from services.tts_service import announce

                announce(f"Warning: trade exit fill not received after {int(elapsed)} seconds")

    async def partial_close_trade(
        self,
        trade_id: UUID,
        quantity: int,
        exit_price: float,
        exit_reason: str,
        time_context: Optional[TimeContext] = None,
        level_tvid: Optional[str] = None,
        ibkr_exit_order_id: Optional[int] = None,
    ) -> PartialCloseResultDict:
        """
        Close part of a trade (partial close at take-profit target).

        Creates a trade_exits record and updates remaining_quantity on the trade.
        Does NOT close the trade entirely - that happens when remaining_quantity reaches 0.

        Args:
            trade_id: ID of trade to partially close
            quantity: Number of contracts to close
            exit_price: Price at which this partial exit occurs
            exit_reason: Reason for exit (target_1, target_2, stop_loss, runner_be_exit)
            time_context: For backtesting/simulation
            ibkr_exit_order_id: IBKR orderId of the leg that fired (SL/TP/exit).
                Stored on trade_exits so the SL/TP fill handlers can detect
                idempotent re-entry via `trade_exit_exists_for_order_id`.

        Returns:
            Dict with exit details and updated trade state
        """
        simulation_timestamp = time_context.current_time if time_context else None
        context_time = simulation_timestamp or datetime.now(pytz.UTC)

        trade = await self.trade_repo.get_trade_by_id(trade_id)
        if not trade:
            raise ValueError(f"Trade {trade_id} not found")

        ticker = trade.get("ticker")
        if not ticker:
            raise ValueError(f"Trade {trade_id} missing ticker field")
        direction = trade.get("direction", "long")
        entry_price = float(trade["entry_price"])
        contract_multiplier = get_contract_multiplier(ticker)

        new_remaining = await self.trade_repo.decrement_remaining_quantity(trade_id, quantity)
        if new_remaining is None:
            raise PartialCloseRaceLostError(trade_id, quantity)

        if direction in ("bullish", "long"):
            pnl_points = exit_price - entry_price
        else:
            pnl_points = entry_price - exit_price

        pnl_dollars = pnl_points * contract_multiplier * quantity

        exit_data = PartialExitInput(
            trade_id=trade_id,
            quantity=quantity,
            exit_price=exit_price,
            exit_reason=exit_reason,
            pnl_points=pnl_points,
            closed_at=context_time,
            level_tvid=level_tvid,
            ibkr_exit_order_id=ibkr_exit_order_id,
        )
        exit_record = await self.trade_repo.create_partial_exit(exit_data)

        # Mark the fired target as filled so it doesn't re-trigger on the next tick
        # Extract level from tp:{level} exit reason format
        if exit_reason.startswith("tp:"):
            tp_level = exit_reason[3:]
            # Find matching target points from exit_settings
            es = trade.get("exit_settings")
            if isinstance(es, str):
                es = json.loads(es)
            if isinstance(es, dict):
                targets_list = es.get("targets", [])
                if isinstance(targets_list, list):
                    for t in targets_list:
                        if (
                            isinstance(t, dict)
                            and t.get("level") == tp_level
                            and t.get("status") != "filled"
                        ):
                            tp_points = t.get("points")
                            if isinstance(tp_points, (int, float)):
                                await self.trade_repo.mark_target_filled(
                                    trade_id, float(tp_points), tp_level
                                )
                                break

        ctx = exec_context_label(
            is_backtest=bool(trade.get("backtest_run_id")), ibkr_mode=self._ibkr_mode
        )
        label = exit_label(exit_reason)
        initial = trade.get("initial_quantity", trade.get("quantity", 1))
        pnl_sign = "+" if pnl_dollars >= 0 else "-"
        display_ticker = trade.get("contract_ticker") or ticker
        log_info(
            f"TradePartialCloseEvent: {ctx} {display_ticker} {direction} | {label} | "
            f"{quantity}/{initial} contracts | {pnl_sign}{abs(pnl_points):.1f} pts | "
            f"{pnl_sign}${abs(pnl_dollars):.0f} {pnl_icon(pnl_dollars >= 0)}",
            "📤",
        )

        # Log to trade_logs
        logger = self._trade_logger
        await logger.log(
            trade_id=trade_id,
            message=f"Partial exit: {exit_reason} - {quantity} @ ${exit_price:.2f} "
            f"(P&L: {pnl_points:+.2f} pts, ${pnl_dollars:+.2f})",
            context_time=context_time,
        )

        # B2 fix: when remaining hits 0, status='closed' is gated by
        # closure_ready inside _finalize_if_ready. Sibling-bracket cancels
        # that mirror back later trigger finalize via the terminal-status
        # hook in IBKREventService._store_order_event.
        trade_closed = False
        if new_remaining == 0:
            # Defensive broker cleanup against Keryx/IBKR divergence.
            # _cancel_broker_orders_for_trade short-circuits when remaining=0.
            fresh = await self.trade_repo.get_trade_by_id(trade_id)
            if (
                fresh
                and self._ibkr
                and self._ibkr.is_connected()
                and not trade.get("backtest_run_id")
            ):
                await self._cancel_broker_orders_for_trade(fresh, reason=exit_reason)

            result = await self._finalize_if_ready(
                trade_id, exit_price, closed_at=simulation_timestamp
            )
            if result:
                trade_closed = True

        return {
            "exit_record": exit_record,
            "remaining_quantity": new_remaining,
            "pnl_points": pnl_points,
            "pnl_dollars": pnl_dollars,
            "trade_closed": trade_closed,
        }

    async def check_exits(
        self,
        ticker: str,
        current_price: float,
        time_context: Optional[TimeContext] = None,
        close_trades_before_on_session: bool = True,
        go_flat_friday: bool = True,
        daily_loss_limit: Optional[float] = None,
        backtest_run_id: Optional[UUID] = None,
        max_open_contracts_overnight: Optional[int] = None,
    ) -> TradeMonitoringResult:
        """
        Check all open trades for exit conditions.

        Delegates to TradeMonitoringService for actual checking logic.

        Args:
            ticker: Ticker symbol to check
            current_price: Current price
            time_context: TimeContext for time-aware operations (None for live trading)
            close_trades_before_on_session: If True, manage open trades into the pre-ON window (BE move at 13:00 PT, forced flat at 14:15 PT)
            go_flat_friday: If True, force-close trades at 13:55 PT on Fridays so nothing carries over the weekend
            daily_loss_limit: If set, close all trades when combined P&L exceeds limit
            backtest_run_id: Backtest run UUID (filters trades and circuit breaker P&L)
            max_open_contracts_overnight: Max contracts allowed overnight (None = no limit)

        Returns:
            TradeMonitoringResult with exit decisions
        """
        return await self._monitoring.check_exits(
            ticker=ticker,
            current_price=current_price,
            time_context=time_context,
            close_trades_before_on_session=close_trades_before_on_session,
            go_flat_friday=go_flat_friday,
            daily_loss_limit=daily_loss_limit,
            backtest_run_id=backtest_run_id,
            max_open_contracts_overnight=max_open_contracts_overnight,
        )

    async def check_and_apply_exits(
        self,
        ticker: str,
        current_price: float,
        time_context: Optional[TimeContext] = None,
        close_trades_before_on_session: bool = True,
        go_flat_friday: bool = True,
        daily_loss_limit: Optional[float] = None,
        backtest_run_id: Optional[UUID] = None,
        max_open_contracts_overnight: Optional[int] = None,
    ) -> list[TradeRow]:
        """
        Check open trades for exits and apply all resulting changes.

        This is the main method for exit monitoring. It:
        1. Calls check_exits() to get exit decisions
        2. Applies peak P&L and drawdown updates
        3. Closes trades that should exit
        4. Broadcasts updates

        Args:
            ticker: Ticker symbol
            current_price: Current underlying price
            time_context: TimeContext for time-aware operations (None for live trading)
            close_trades_before_on_session: If True, manage open trades into the pre-ON window (BE move at 13:00 PT, forced flat at 14:15 PT)
            go_flat_friday: If True, force-close trades at 13:55 PT on Fridays so nothing carries over the weekend
            daily_loss_limit: If set, close all trades when combined P&L exceeds limit
            backtest_run_id: Backtest run UUID (filters trades and circuit breaker P&L)

        Returns:
            List of closed trades
        """
        # Get exit decisions
        result = await self.check_exits(
            ticker,
            current_price,
            time_context=time_context,
            close_trades_before_on_session=close_trades_before_on_session,
            go_flat_friday=go_flat_friday,
            daily_loss_limit=daily_loss_limit,
            backtest_run_id=backtest_run_id,
            max_open_contracts_overnight=max_open_contracts_overnight,
        )

        # Apply peak P&L updates (repo handles cache vs DB based on backtest mode)
        for trade_id, peak_pnl in result.peak_pnl_updates:
            await self.trade_repo.update_peak_pnl(trade_id, peak_pnl)

        # Apply max drawdown updates
        for trade_id, drawdown in result.max_drawdown_updates:
            await self.trade_repo.update_max_drawdown(trade_id, drawdown)

        # Apply tighter stop triggers
        for trade_id, stop_price, level in result.tighter_stop_triggers:
            await self.trade_repo.activate_tighter_stop(trade_id, stop_price, level)

            # Modify broker stop order via BracketController (in-place modify
            # of each native bracket's SL with the new stop price; same
            # orderId, transmit=True on resubmit).
            # `level` carries the management trigger ('tighten_on_in_profit',
            # 'tighten_on_tp', 'stale_trade_be', 'pre_on_be') — retags
            # keryx_orders.exit_reason on the SL leg so a subsequent fill
            # books trade_exits with the correct reason.
            if self.bracket is not None:
                ok, _err = await self.bracket.request_modify(
                    trade_id,
                    new_stop_price=stop_price,
                    stop_modify_reason=level,
                    log_label="tighter",
                )
                if not ok:
                    await self._trade_logger.log_broker_error(
                        trade_id, "modify stop (tighter)", f"target=${stop_price:.2f}"
                    )

            if time_context is None:
                refreshed = await self.trade_repo.get_trade_by_id(trade_id)
                if refreshed:
                    await get_event_bus().publish(
                        "TradeSettingsChangedEvent",
                        TradeSettingsChangedEvent(
                            trade=refreshed,
                            timestamp=datetime.now(pytz.UTC),
                            changed_fields=["stop_loss", "tighter_stop_triggered"],
                        ),
                    )

        # Execute partial close exits — bookkeeping only. For bracketed
        # trades, IBKR's bracket TP-limit fires at the broker and
        # handle_tp_fill reconciles into Keryx state; the evaluate_trade gate
        # blocks decisions in IBKR-owned states so this loop only runs for
        # backtest/SIM trades.
        #
        # Margin-trim partial closes also flow through here. Until
        # BracketController.request_partial_close exists, operators must NOT
        # enable max_open_contracts_overnight on live bracketed trades —
        # broker-side trim would silently no-op.
        for pc_decision in result.partial_close_exits:
            partial_result = await self.partial_close_trade(
                trade_id=pc_decision.trade_id,
                quantity=pc_decision.quantity,
                exit_price=pc_decision.exit_price,
                exit_reason=pc_decision.exit_reason,
                time_context=time_context,
                level_tvid=pc_decision.level_tvid,
            )

            # Publish partial close event (subscriber handles WebSocket + TTS)
            trade = pc_decision.trade
            partial_close_event = TradePartialCloseEvent(
                trade_id=str(pc_decision.trade_id),
                ticker=str(trade.get("contract_ticker") or trade.get("ticker", "")),
                direction=trade.get("direction", ""),
                quantity=pc_decision.quantity,
                remaining_quantity=partial_result["remaining_quantity"],
                exit_price=pc_decision.exit_price,
                exit_reason=pc_decision.exit_reason,
                pnl_points=partial_result["pnl_points"],
                pnl_dollars=partial_result["pnl_dollars"],
                timestamp=datetime.now(pytz.UTC),
                time_context=time_context,
            )
            await get_event_bus().publish("TradePartialCloseEvent", partial_close_event)

        # Execute exit decisions
        closed = []
        is_backtest = time_context is not None and time_context.current_time is not None
        for decision in result.exits:
            # BT stop fill-realism adjustment: when the sampled price was
            # far past the stop (downsampling gap), check_stop_loss returns
            # exit_underlying=stop_price to model a real resting-stop fill.
            # Live exits get reconciled from the actual IBKR fill, so this
            # log only makes sense in backtest.
            if (
                is_backtest
                and decision.sample_price is not None
                and float(decision.exit_underlying) != float(decision.sample_price)
            ):
                slip_pts = float(decision.sample_price) - float(decision.exit_underlying)
                await self._trade_logger.log(
                    decision.trade_id,
                    f"BT STOP SLIP: sample=${float(decision.sample_price):.2f} → "
                    f"fill=${float(decision.exit_underlying):.2f} "
                    f"({slip_pts:+.2f} pts)",
                    time_context.current_time,  # type: ignore[union-attr]
                )

            closed_trade = await self.close_trade(
                decision.trade_id,
                float(decision.exit_underlying),
                decision.reason,
                time_context=time_context,
            )
            if closed_trade is None:
                continue  # Broker exit failed — trade kept open for retry

            # Skip event publish for closing trades — finalize_close handles it
            # after IBKR fill confirmation
            if closed_trade.get("status") == "closing":
                continue

            closed.append(closed_trade)

            # Publish trade closed event (subscriber handles WebSocket + TTS)
            trade_event = TradeClosedEvent(
                trade=closed_trade,
                exit_reason=decision.reason,
                timestamp=datetime.now(pytz.UTC),
                time_context=time_context,
            )
            await get_event_bus().publish("TradeClosedEvent", trade_event)

        # Cancel all pending orders in the pre-ON window (regardless of setting)
        if result.is_eod:
            pending = await self.trade_repo.get_pending_trades_by_ticker(ticker)
            sim_closed_at = time_context.current_time if time_context else None
            for p in pending:
                await self.trade_repo.cancel_trade(
                    p["id"], status="expired", closed_at=sim_closed_at
                )

        return closed

    async def check_open_trades(
        self,
        ticker: str,
        current_price: float,
        time_context: Optional[TimeContext] = None,
        close_trades_before_on_session: bool = True,
        go_flat_friday: bool = True,
        daily_loss_limit: Optional[float] = None,
        backtest_run_id: Optional[UUID] = None,
        max_open_contracts_overnight: Optional[int] = None,
    ) -> list[TradeRow]:
        """
        Check open trades against current price for stop/target.

        This is an alias for check_and_apply_exits() for backward compatibility
        with code that used TradeManager.check_open_trades().

        Args:
            ticker: Ticker symbol
            current_price: Current underlying price
            time_context: TimeContext for time-aware operations (None for live trading)
            close_trades_before_on_session: If True, manage open trades into the pre-ON window (BE move at 13:00 PT, forced flat at 14:15 PT)
            go_flat_friday: If True, force-close trades at 13:55 PT on Fridays so nothing carries over the weekend
            daily_loss_limit: If set, close all trades when combined P&L exceeds limit
            backtest_run_id: Backtest run UUID (filters trades and circuit breaker P&L)
            max_open_contracts_overnight: Max contracts allowed overnight (None = no limit)

        Returns:
            List of closed trades
        """
        return await self.check_and_apply_exits(
            ticker,
            current_price,
            time_context=time_context,
            close_trades_before_on_session=close_trades_before_on_session,
            go_flat_friday=go_flat_friday,
            daily_loss_limit=daily_loss_limit,
            backtest_run_id=backtest_run_id,
            max_open_contracts_overnight=max_open_contracts_overnight,
        )

    async def get_open_trades_by_run_id(self, run_id: UUID) -> list[TradeRowWithContext]:
        """
        Get open trades for a specific backtest run.

        Used by the backtest safety net to find trades that leaked past EOD close.

        Args:
            run_id: Backtest run UUID

        Returns:
            List of open trade rows from the specified backtest run
        """
        from repositories.trades import OPEN_STATUSES

        return await self.trade_repo.get_trades_by_run(OPEN_STATUSES, run_id)

    async def trigger_pending_orders(
        self,
        ticker: str,
        current_price: float,
        time_context: Optional["TimeContext"] = None,
    ) -> None:
        """
        Check pending limit orders for triggering.

        For each pending order, if the limit price is reached, convert to
        open trade:
          - Bullish: trigger when price drops to/below limit (buy the dip)
          - Bearish: trigger when price rises to/above limit (sell the rally)

        Publishes TradeTriggeredEvent for each triggered trade (for TTS announcements).

        Args:
            ticker: Ticker symbol
            current_price: Current price
            time_context: Optional context for backtesting (skips TTS)
        """
        pending_trades = await self.trade_repo.get_pending_trades_by_ticker(ticker)
        if not pending_trades:
            return

        decisions = []

        for pending in pending_trades:
            # limit_price comes from the keryx_orders entry leg via the
            # repository's LATERAL join. A NULL limit_price means there's
            # no broker LMT to evaluate — either the entry leg is missing
            # OR the entry order is MKT (intended_price NULL). MKT-entry
            # trades pass through 'pending' status only during the brief
            # window between row insert and entry fill; on_entry_fill
            # promotes them. Trigger_pending_orders is for LMT entries
            # waiting on a price hit — not MKT entries.
            #
            # The prior fallback to entry_price (the resolved alert price)
            # caused the 2026-05-26 orphan-trade incident: every MKT entry
            # tautologically satisfied `current_price >= entry_price` /
            # `<= entry_price` against its own creation tick, and a race
            # with `submit_bracket`'s bind step let the bracket-existence
            # guard (`trade_has_brackets`) return False — so this loop
            # deleted the freshly-placed pending trade while its IBKR
            # brackets were still in flight to the broker.
            raw_lp = pending.get("limit_price")
            if raw_lp is None:
                continue
            limit_price = float(raw_lp)
            direction = pending.get("direction", "bullish")

            should_trigger = False
            if direction in ("bullish", "long") and current_price <= limit_price:
                should_trigger = True
            elif direction in ("bearish", "short") and current_price >= limit_price:
                should_trigger = True

            if should_trigger:
                # If the limit is queued at the broker, IBKR drives the fill
                # via on_entry_fill — do not double-place via _create_trade.
                if await self.trade_repo.trade_has_brackets(pending["id"]):
                    continue
                decisions.append(
                    PendingTradeDecision(
                        pending_trade=pending,  # TradeRow, no dict() wrapping needed
                        trigger_price=current_price,
                        trade_alert_qualification_id=pending.get("trade_alert_qualification_id"),
                        # TradeRow uses trade_alert_qualification_id, not alert_id
                        alert_id=cast(Optional[UUID], pending.get("alert_id")),
                    )
                )
                log_info(
                    f"TradeTriggeredEvent: {ticker} {direction} | "
                    f"limit ${limit_price} hit at ${current_price}",
                    "⚡",
                )
                trig_now = (
                    time_context.current_time
                    if time_context and time_context.current_time
                    else datetime.now(pytz.UTC)
                )
                trig_logger = self._trade_logger
                await trig_logger.log(
                    pending["id"],
                    f"PENDING TRIGGERED: price ${current_price:.2f} hit limit ${limit_price:.2f}",
                    trig_now,
                )

        if not decisions:
            return

        event_bus = get_event_bus()

        for decision in decisions:
            pending_data = decision.pending_trade
            direction = pending_data["direction"]

            # Delete pending trade
            await self.trade_repo.delete_pending_trade(pending_data["id"])

            # Extract exit settings from pending trade's exit_settings JSONB
            pending_exit_settings = pending_data.get("exit_settings") or {}
            if isinstance(pending_exit_settings, str):
                import json

                try:
                    pending_exit_settings = json.loads(pending_exit_settings)
                except (json.JSONDecodeError, TypeError) as e:
                    log_error(f"Failed to parse pending exit_settings: {e}")
                    pending_exit_settings = {}

            # Open the actual trade with exit settings from pending order
            # Cast JSONB exit_settings to ExitSettingsDict for type safety
            exit_config: Optional[ExitSettingsDict] = (
                cast(ExitSettingsDict, pending_exit_settings) if pending_exit_settings else None
            )
            # Pass backtest_run_id from pending trade so _create_trade can
            # correctly filter open trades during direction-change logic
            pending_run_id = pending_data.get("backtest_run_id")
            pending_run_id_str = str(pending_run_id) if pending_run_id else None
            # Limit price for IBKR order (not the trigger price). Sourced
            # from the keryx_orders entry leg.
            limit_val = pending_data.get("limit_price")
            pending_limit = (
                float(limit_val) if isinstance(limit_val, (int, float, Decimal, str)) else None
            )
            # Pending trade's stored quantity reflects the user's modal choice
            # (or the qualification-adjusted quantity for alert-driven pendings).
            # Without this, _create_trade falls back to profile default and
            # ignores the user's explicit quantity. The column is
            # initial_quantity.
            pending_qty_val = pending_data.get("initial_quantity")
            pending_qty = int(pending_qty_val) if pending_qty_val is not None else None
            trade = await self._create_trade(
                decision.alert_id,
                {
                    "ticker": ticker,
                    "direction": direction,
                    "price": decision.trigger_price,
                    "source": str(pending_data.get("alert_source") or ""),
                },
                trade_alert_qualification_id=decision.trade_alert_qualification_id,
                account_name=pending_data.get("trading_account"),
                ticker=ticker,
                exit_settings_config=exit_config,
                time_context=time_context,
                backtest_run_id=pending_run_id_str,
                entry_limit_price=pending_limit,
                quantity_override=pending_qty,
            )

            # Publish trade event for TTS announcement
            await event_bus.publish(
                "TradeTriggeredEvent",
                TradeTriggeredEvent(
                    trade=trade,
                    timestamp=datetime.now(pytz.UTC),
                    time_context=time_context,
                ),
            )

    async def check_live_orders(
        self,
        ticker: str,
    ) -> List[TradeRow]:
        """
        Check live broker orders for status updates.

        Safety net: syncs broker order status back to DB. Since we use market
        orders that fill instantly, the primary integration is in the trade
        lifecycle methods. This catches edge cases:
        - Fill price differs from alert price → correct entry_price in DB
        - Stop triggered by IBKR directly → close trade in DB (4E)

        Args:
            ticker: Ticker symbol to check

        Returns:
            List of trades with updated status (if any changes applied)
        """
        if not self._ibkr:
            return []

        open_trades = await self.trade_repo.get_open_trades_by_ticker(ticker)
        updated: List[TradeRow] = []
        for trade in open_trades:
            brackets = await self.trade_repo.get_brackets_for_trade(trade["id"])
            entry_oids: list[int] = [
                int(oid) for b in brackets if (oid := b.get("ibkr_entry_order_id")) is not None
            ]
            if not entry_oids:
                continue

            # The entry-price correction below races the IBKR fill-event
            # handler in ``BracketController.on_entry_fill``; if we land here
            # while the bracket is still awaiting_entry (or a modify is in
            # flight), ``request_modify`` would reject and log a spurious
            # broker error. The correction is idempotent across ticks —
            # next tick the brackets are 'open' and the same slippage
            # resolves cleanly. Per-bracket state is derived from the
            # order tables.
            entry_correction_allowed = False
            if brackets and self.bracket is not None:
                first_state = await self.bracket.derive_state_for_bracket(brackets[0])
                entry_correction_allowed = first_state == "open"

            # Check entry order fill price. Brackets are concurrent MKT entries
            # on liquid futures so fill prices match within a tick — the first
            # filled bracket's price is taken as authoritative for correction.
            entry_fill_price: Optional[float] = None
            for oid in entry_oids:
                status = await self._ibkr.get_order_status(int(oid))
                if status and status.get("status") == "Filled":
                    fp = status.get("avgFillPrice")
                    if fp:
                        entry_fill_price = float(fp)
                        break
            if (
                entry_correction_allowed
                and entry_fill_price is not None
                and round(entry_fill_price, 2) != float(trade["entry_price"])
                and self.bracket is not None
            ):
                # Poll backstop. The fill-time path on_entry_fill →
                # _maybe_promote_trade_to_open → reconcile_entry_fill runs
                # first; this loop catches missed events (reconnect, dropped
                # callback). reconcile_entry_fill is idempotent.
                await self.bracket.reconcile_entry_fill(trade["id"], entry_fill_price)
                # NOTE: Do NOT append to `updated` here. This trade is still open —
                # only its entry price was corrected. Callers treat `updated` as
                # closed trades (TTS, WebSocket), so adding open trades here
                # produces a bogus "trade closed, $0 profit" announcement.

            # Per-bracket SL safety net for missed execDetailsEvent. The
            # event-driven path (IBKREventService → handle_sl_fill) is
            # authoritative; this catches fills that landed at IBKR but didn't
            # reach us (reconnect, dropped event, etc.).
            #
            # CRITICAL: do NOT call close_trade() here. The 2026-05-08 trade
            # 3dc801cd incident was caused by the legacy form of this loop
            # firing close_trade() with the FULL trade quantity on top of
            # IBKR's already-completed bracket cleanup, opening a fresh
            # opposing position. The new path mirrors what _reconcile_exit_fill
            # does: per-bracket handle_sl_fill, which marks each bracket
            # closed and decrements remaining_quantity by exactly that
            # bracket's qty. handle_sl_fill is idempotent (skips brackets
            # already in TERMINAL_STATES), so an event-then-poll race is safe.
            if self.bracket is None:
                continue
            for b in brackets:
                stop_oid = b.get("ibkr_stop_order_id")
                if not stop_oid:
                    continue
                derived_state = await self.bracket.derive_state_for_bracket(b)
                if derived_state in TERMINAL_STATES:
                    continue
                stop_status = await self._ibkr.get_order_status(int(stop_oid))
                if not (stop_status and stop_status.get("status") == "Filled"):
                    continue
                stop_fill_price = stop_status.get("avgFillPrice")
                if stop_fill_price is None:
                    continue
                bracket_qty = int(b.get("quantity") or 0)
                if bracket_qty <= 0:
                    continue
                log_info(
                    f"check_live_orders: SL safety-net detected fill orderId={stop_oid} "
                    f"@ ${float(stop_fill_price):.2f} for trade {trade['id']} bracket "
                    f"tp_rank={b.get('tp_rank')} — routing to handle_sl_fill"
                )
                await self._trade_logger.log(
                    trade["id"],
                    f"IBKR STOP FILL DETECTED (safety net): orderId={stop_oid} "
                    f"@ ${float(stop_fill_price):.2f} — handling per-bracket close",
                )
                try:
                    await self.handle_sl_fill(
                        trade_id=trade["id"],
                        fill_price=float(stop_fill_price),
                        order_id=str(stop_oid),
                        slice_qty=bracket_qty,
                        is_final=True,
                    )
                except Exception as e:  # noqa: BLE001 — safety net must not crash poll loop
                    log_warning(
                        f"check_live_orders: handle_sl_fill failed for trade "
                        f"{trade['id']} orderId={stop_oid}: {e}"
                    )
        return updated

    # =========================================================================
    # PUBLIC API - Trade Queries
    # =========================================================================

    async def get_open_trades(
        self,
        ticker: Optional[str] = None,
        backtest_run_id: Optional[UUID] = None,
        today_start: Optional[datetime] = None,
    ) -> list[TradeRowWithContext]:
        """
        Get open trades. Backtest mode uses cache-aware repo; live mode uses non-backtest query.

        Args:
            ticker: Filter by ticker (optional)
            backtest_run_id: If set, strict backtest scoping (cache-aware).
                             If None, returns non-backtest open trades.
            today_start: Only return trades opened on or after this time

        Returns:
            List of open trade dicts
        """
        return await self.repos.trades.get_open_trades_by_ticker(
            ticker=ticker,
            backtest_run_id=backtest_run_id,
            today_start=today_start,
        )

    async def _close_opposing_trades(
        self,
        ticker: str,
        direction: Optional[str],
        time_context: Optional[TimeContext] = None,
        backtest_run_id: Optional[str] = None,
        source_filter: Optional[frozenset[str]] = None,
        reason: str = "direction_change",
        closed_by_ref: Optional[str] = None,
    ) -> list[UUID]:
        """Close opposing-direction trades, optionally filtered by alert source.

        Args:
            source_filter: If set, only close trades whose alert_source is in this set.
            reason: Exit reason string (e.g. rev_direction_change, mac_direction_change).
            closed_by_ref: Reference to what caused the closure (e.g. "trade:{id}" or "alert:{id}").

        Returns:
            List of closed trade IDs.
        """
        if not direction:
            return []

        backtest_run_uuid = UUID(backtest_run_id) if backtest_run_id else None
        open_trades = await self.get_open_trades(ticker, backtest_run_id=backtest_run_uuid)

        opposite_direction = "short" if direction == "bullish" else "long"

        exit_price: Optional[float] = None
        if self.price_provider:
            exit_price = await self.price_provider.get_price(ticker, time_context)
        if exit_price is None:
            log_warning("Direction change exit: no price available for closing trades")
            return []

        closed_ids: list[UUID] = []
        for trade in open_trades:
            if source_filter and trade.get("alert_source") not in source_filter:
                continue
            trade_dir = trade.get("direction")
            if trade_dir != opposite_direction:
                continue

            closed = await self.close_trade(
                trade["id"],
                exit_price,
                reason,
                time_context=time_context,
                closed_by_ref=closed_by_ref,
            )
            if closed is not None:
                closed_ids.append(trade["id"])

        return closed_ids

    async def get_trade(self, trade_id: UUID) -> Optional[Trade]:
        """
        Get a specific trade by ID.

        Args:
            trade_id: Trade UUID

        Returns:
            Trade object or None if not found
        """
        row = await self.trade_repo.get_trade_by_id(trade_id)
        if row is None:
            return None
        # Trade.from_dict accepts any dict - domain model boundary
        return Trade.from_dict(row)  # type: ignore[arg-type]  # TradeRow is a valid dict

    async def get_alert_confidence(self, alert_id: str) -> Optional[TradeAlertWithQualification]:
        """
        Get existing confidence record for an alert.

        Args:
            alert_id: Alert ID (string UUID)

        Returns:
            Qualification dict with alert data or None if not found
        """
        result = await self.alert_repo.get_confidence_with_alert(UUID(alert_id))
        # Repository returns complex join - cast to TypedDict
        return cast(Optional[TradeAlertWithQualification], result)

    async def get_closed_trades_for_run(
        self,
        run_id: UUID,
        day_start: Optional[datetime] = None,
        day_end: Optional[datetime] = None,
    ) -> list[TradeRowWithContext]:
        """
        Get closed trades for a backtest run.

        Args:
            run_id: Backtest run UUID
            day_start: Optional start of day filter (timezone-aware datetime)
            day_end: Optional end of day filter (timezone-aware datetime)

        Returns:
            List of closed trade dicts with qualification details
        """
        from repositories.trades import CLOSED_STATUSES

        return await self.trade_repo.get_trades_by_run(
            CLOSED_STATUSES, run_id, day_start=day_start, day_end=day_end
        )

    # =========================================================================
    # PRIVATE - Trade Creation
    # =========================================================================

    async def _create_trade(
        self,
        alert_id: Optional[UUID],  # None for manual trades
        alert: ParsedTradeAlertDict,
        trade_alert_qualification_id: Optional[UUID] = None,
        qualification_tags: Optional[list[str]] = None,
        qualification_result: Optional[TradeAlertQualificationResult] = None,
        account_name: Optional[str] = None,
        ticker: Optional[str] = None,
        time_context: Optional[TimeContext] = None,
        backtest_run_id: Optional[str] = None,
        position_config: Optional[PositionSettings] = None,
        profile_name: Optional[str] = None,
        exit_settings_config: Optional[ExitSettings | ExitSettingsDict] = None,
        quantity_override: Optional[int] = None,
        extra_exit_settings: Optional[dict[str, object]] = None,
        entry_limit_price: Optional[float] = None,
    ) -> TradeRow:
        """
        Create and open a new trade (simulated or live).

        Exit conditions are determined by the specified profile's exit_settings,
        which are resolved to static prices at trade creation time.

        Args:
            alert_id: Alert UUID
            alert: Alert data dict
            trade_alert_qualification_id: UUID of confidence record
            qualification_tags: List of qualification tag strings
            qualification_result: Full qualification result with scores and context
            account_name: Account to use
            ticker: Ticker to trade
            time_context: For backtesting
            backtest_run_id: UUID of the backtest run
            position_config: Position settings (ticker, quantity) - validated Pydantic model
            profile_name: Profile to use for exit settings. If None, uses system default.
            exit_settings_config: Exit settings config to resolve (bypasses profile lookup)
            quantity_override: Explicit quantity override (e.g., from manual trade UI)
        """
        # Extract timestamp from historical context if provided
        simulation_timestamp = time_context.current_time if time_context else None

        # Get position config from profile or use provided override
        if position_config is None:
            config_service = get_profile_config_service()
            if config_service:
                position_config = await config_service.get_position_settings()
            else:
                raise ValueError("position_config required when profile config service unavailable")

        # Determine account label
        is_backtest = account_name == "Backtest"
        if not is_backtest and account_name is None:
            account_name = get_trading_account_label(
                is_backtest=False, live_trading=self.system_config.live_trading
            )

        ticker = ticker or position_config.ticker or alert.get("ticker") or "MES"
        trade_quantity = (
            quantity_override if quantity_override is not None else position_config.quantity
        )

        # Reduce quantity if qualification determined partial room available
        if qualification_result and qualification_result.adjusted_quantity is not None:
            trade_quantity = min(trade_quantity, qualification_result.adjusted_quantity)

        direction = alert.get("direction") or "bullish"

        # Always use authoritative price, never alert price
        # Alert prices from TradingView don't match actual market data
        # Unified path: price_provider handles both backtest (via time_context)
        # and live/SIM (via DB with freshness check)
        if not self.price_provider:
            raise ValueError("No price_provider available for trade entry")
        entry_price_float = await self.price_provider.get_price(ticker, time_context)
        if entry_price_float is None:
            if time_context and time_context.current_time:
                raise ValueError(
                    f"No price available for {ticker} at {time_context.current_time:%H:%M:%S}"
                )
            raise ValueError(f"No price available for {ticker} (stale or missing)")

        # Backtest entry slippage: alert fires at bar close but live IBKR
        # market-order fills land ~5 seconds later at the next 5s bar's price.
        # Model this by advancing 5s and using the resulting price as the entry.
        # MNQ/MES only (tickers with observed slippage); skipped in live where
        # real broker fills reconcile exit_price anyway.
        signal_entry_price: Optional[float] = None
        if (
            time_context is not None
            and time_context.current_time is not None
            and ticker in ("MNQ", "MES")
        ):
            slipped = time_context.get_price_at(
                time_context.current_time + timedelta(seconds=5), ticker
            )
            if slipped is not None and slipped != entry_price_float:
                signal_entry_price = entry_price_float
                entry_price_float = slipped

        entry_price = Decimal(str(entry_price_float))
        log_debug(f"Entry price from price_provider: {entry_price}")

        # Get exit_settings and resolve to static prices BEFORE closing opposing trades.
        # Both live and backtest: exit_settings_config from active profile via subscriber
        # Fallback to profile_name lookup only for manual trades
        if exit_settings_config:
            exit_settings_resolved = self._resolve_exit_settings_from_config(
                exit_settings_config, float(entry_price), direction, time_context
            )
            log_debug(
                f"_create_trade: Using exit_settings_config, resolved={exit_settings_resolved is not None}"
            )
        else:
            if not profile_name:
                raise ValueError(
                    "profile_name is required when exit_settings_config is not provided"
                )
            exit_settings_resolved = await self._resolve_exit_settings(
                float(entry_price), direction, profile_name, alert.get("source")
            )
            log_debug(
                f"_create_trade: profile={profile_name}, exit_settings_resolved={exit_settings_resolved is not None}"
            )

        backtest_run_uuid = UUID(backtest_run_id) if backtest_run_id else None

        # Asymmetric direction-change closure (per-source close-rows). Resolve
        # which opposing sources this opener may close; if it faces an opposing
        # open trade it may NOT close, SKIP the open (the higher-precedence
        # position wins) → DirectionChangeBlockedError → yielded_to_<source>.
        # Manual/unknown opener → close-all fallback (closeable=None).
        from ._dir_change_filter import (
            closeable_opposing_sources,
            dir_change_exit_reason,
            find_blocking_source,
        )

        opposite_direction = "short" if direction == "bullish" else "long"
        _open_for_dir_change = await self.get_open_trades(ticker, backtest_run_id=backtest_run_uuid)
        _opposing_sources = [
            t.get("alert_source")
            for t in _open_for_dir_change
            if t.get("direction") == opposite_direction
        ]

        # Only resolve the close-matrix when there is actually an opposing trade
        # to decide about — avoids a profile fetch on the common no-opposing path.
        closeable: Optional[frozenset[str]] = None
        if _opposing_sources:
            alert_types = None
            _cfg_svc = get_profile_config_service()
            if _cfg_svc is not None:
                _profile_settings = await _cfg_svc.get_profile_settings()
                alert_types = _profile_settings.qualification.alert_types
            closeable = (
                closeable_opposing_sources(alert.get("source"), alert_types)
                if alert_types is not None
                else None
            )
            blocker = find_blocking_source(closeable, _opposing_sources)
            if blocker is not None:
                raise DirectionChangeBlockedError(blocker)

        direction_change_ids = await self._close_opposing_trades(
            ticker,
            direction,
            time_context,
            backtest_run_id,
            source_filter=closeable,
            reason=dir_change_exit_reason(alert.get("source")),
        )
        direction_change_count = len(direction_change_ids)

        # Overnight-cap safety net (post-close): clamp/raise on the OVERNIGHT cap
        # when opening outside RTH. Runs AFTER the direction-change close above, so
        # it OBSERVES the freed slots rather than predicting them — a net-neutral
        # reversal (opposing already closed) opens, while a genuine same-direction
        # full book still blocks. This is the sole overnight-cap enforcement for
        # paths that bypass the qualifier (pending-LMT triggers, manual sim trades);
        # the alert path is already cleared by the qualifier's opposing-aware Stage 9.
        _eff_time = simulation_timestamp if simulation_timestamp else datetime.now(self.tz)
        if not is_market_open(ticker, _eff_time, allow_extended_hours=False):
            _cfg_svc = get_profile_config_service()
            _mgmt = await _cfg_svc.get_management_settings() if _cfg_svc else None
            _max_on = _mgmt.max_open_contracts_overnight if _mgmt else None
            if _max_on is not None:
                _open = await self.trade_repo.get_open_trades_by_ticker(
                    ticker=ticker, backtest_run_id=backtest_run_uuid
                )
                _open_qty = sum(
                    int(t.get("remaining_quantity") or t.get("initial_quantity") or 0)
                    for t in _open
                )
                _available = _max_on - _open_qty
                if _available < trade_quantity:
                    log_info(
                        f"Overnight cap clamp: qty {trade_quantity} → "
                        f"{max(0, _available)} ({_open_qty}/{_max_on} already open)"
                    )
                    trade_quantity = max(0, _available)
                if trade_quantity <= 0:
                    raise ValueError(
                        f"Overnight cap exhausted for {ticker}: {_open_qty}/{_max_on} already open"
                    )

        # Re-check circuit breaker after direction_change closures.
        # The initial CB check in AlertQualifierSubscriber uses pre-closure P&L,
        # which can be masked by unrealized gains on the trades we just closed.
        if direction_change_count > 0:
            # ProfileConfigService handles both live (DB) and backtest (override)
            dll: float | None = None
            config_service = get_profile_config_service()
            if config_service:
                mgmt = await config_service.get_management_settings()
                dll = mgmt.daily_loss_limit

            if dll is not None:
                current_time = time_context.current_time if time_context else datetime.now(self.tz)
                assert current_time is not None
                from utils.time import session_range_utc, trading_date_for

                today_start, _ = session_range_utc(trading_date_for(current_time))

                realized_pnl = await self.repos.trades.get_daily_realized_pnl(
                    today_start, backtest_run_uuid
                )

                remaining_open = await self.repos.trades.get_open_trades_by_ticker(
                    ticker=ticker, backtest_run_id=backtest_run_uuid, today_start=today_start
                )
                combined_pnl = await self.trade_repo.get_daily_combined_pnl(
                    today_start=today_start,
                    open_trades=remaining_open,
                    current_price=float(entry_price),
                    ticker=ticker,
                    realized_pnl=realized_pnl,
                )

                from constants.market import CB_ENTRY_BUFFER_FACTOR

                effective_dll = dll * CB_ENTRY_BUFFER_FACTOR
                if combined_pnl <= -effective_dll:
                    log_info(
                        f"🚨 Circuit breaker triggered after direction_change: "
                        f"${abs(combined_pnl):.0f} combined loss "
                        f"(limit: ${dll:.0f}, buffer=10%), blocking new trade"
                    )
                    raise CircuitBreakerBlockedError(combined_pnl, dll)

        # Direction-change closes are async at the broker (Path-3 MKT exit;
        # the flat position lands a few seconds later via execDetails). Wait
        # for IBKR to confirm the opposing position flat before placing the new
        # entry, so the open-position guard doesn't abort against a position
        # that is already on its way out.
        if direction_change_count > 0 and not backtest_run_id:
            await self._await_ibkr_flat_for_direction_change(ticker, direction)

        # Build unified targets[] list from take_profit settings
        unified_targets: list[TargetDict] = []
        tp_settings = exit_settings_resolved.get("take_profit") if exit_settings_resolved else None
        kl_targets: list[ResolvedTargetDict] = []
        kl_distribution: list[int] = [100]
        kl_max_targets: int = 1
        fixed_twotp_cfg = get_fixed_twotp_cfg(tp_settings)
        if fixed_twotp_cfg is not None:
            # Fixed two-target TP — bypass KL/fallback/remainder scanning entirely.
            unified_targets.extend(
                build_fixed_twotp_targets(fixed_twotp_cfg, float(entry_price), direction)
            )
            log_info(
                f"Fixed twotp TP: {unified_targets[0]['quantity']}x "
                f"@ {unified_targets[0]['points']:.0f}pts "
                f"({unified_targets[0]['level_price']:.2f}), "
                f"{unified_targets[1]['quantity']}x "
                f"@ {unified_targets[1]['points']:.0f}pts "
                f"({unified_targets[1]['level_price']:.2f})"
            )
        elif isinstance(tp_settings, dict):
            kl_config = tp_settings.get("key_level")
            if kl_config and isinstance(kl_config, dict) and kl_config.get("enabled"):
                # Get levels and zones: TimeContext for backtest, repository for live
                if time_context:
                    kl_levels = time_context.get_levels(ticker)
                    from ._zone_health_tracker import get_excluded_zone_ids

                    kl_zones: list[ZoneLikeDict] = [
                        cast(ZoneLikeDict, z)
                        for z in time_context.get_active_zones(
                            ticker, excluded_ids=get_excluded_zone_ids(ticker)
                        )
                    ]
                else:
                    kl_levels = await self.repos.levels.get_levels_as_dict(ticker)
                    kl_zones = [
                        cast(ZoneLikeDict, dict(z))
                        for z in await self.repos.zones.get_current_zones(ticker)
                    ]

                trading_date = (
                    time_context.current_time.date()
                    if time_context and time_context.current_time
                    else today_pt()
                )

                # Read zone health from tracker (works in both live and backtest)
                tracker = get_zone_health_tracker(ticker)
                if tracker:
                    health_map = tracker.get_health_map()
                    for zone in kl_zones:
                        zt = float(zone.get("top", zone.get("top_price", 0)))
                        zb = float(zone.get("bottom", zone.get("bottom_price", 0)))
                        key = (zt, zb)
                        if key in health_map:
                            zone["health"] = health_map[key]

                min_distance = float(tp_settings.get("min_level_distance_points", 20.0))
                kl_max_targets = int(kl_config.get("max_targets", 1))
                kl_distribution = kl_config.get("distribution", [100])
                kl_spacing = float(kl_config.get("min_target_spacing", 15.0))
                kl_targets = resolve_key_level_targets(
                    levels=kl_levels,
                    entry_price=float(entry_price),
                    direction=direction,
                    min_profit_points=min_distance,
                    current_date=trading_date,
                    zones=kl_zones,
                    ticker=ticker,
                    max_targets=kl_max_targets,
                    min_target_spacing=kl_spacing,
                )
                if kl_targets:
                    quantities = distribute_contracts(
                        initial_qty=trade_quantity,
                        distribution=kl_distribution,
                        num_found=len(kl_targets),
                    )
                    for kl_target, qty in zip(kl_targets, quantities, strict=False):
                        level_name = kl_target.get("level_name", "key_level")
                        clean_level = _strip_fvg_price_suffix(level_name)
                        target_dict: TargetDict = {
                            "points": float(kl_target["target_points"]),
                            "quantity": qty,
                            "level": clean_level,
                            "origin": "auto",
                            "status": "pending",
                            "level_price": float(
                                kl_target.get("level_price", kl_target["target_price"])
                            ),
                        }
                        if kl_target.get("tvid"):
                            target_dict["tvid"] = kl_target["tvid"]
                        unified_targets.append(target_dict)
                        health_str = (
                            f", zone_health={kl_target['zone_health']:.0%}"
                            if "zone_health" in kl_target
                            else ""
                        )
                        log_info(
                            f"Key level TP: {kl_target['level_name']} at "
                            f"{kl_target['target_price']:.2f} "
                            f"({kl_target['target_points']:.1f}pts, "
                            f"qty={qty}{health_str})"
                        )
                else:
                    log_debug("Key level TP: no eligible levels found ahead of trade")

            # Fallback TP: if no KL target within fallback_pts, use fixed-interval
            fallback_pts = tp_settings.get("fallback_pts")
            if fallback_pts and isinstance(fallback_pts, (int, float)):
                fallback_pts = float(fallback_pts)
                nearest_kl_pts = min(
                    (t["points"] for t in unified_targets if t.get("level") != "remainder"),
                    default=None,
                )
                if nearest_kl_pts is None or nearest_kl_pts > fallback_pts:
                    # Replace KL targets with fallback targets using profile distribution
                    unified_targets = [t for t in unified_targets if t.get("level") == "remainder"]
                    fb_quantities = distribute_contracts(
                        initial_qty=trade_quantity,
                        distribution=kl_distribution,
                        num_found=kl_max_targets,
                    )
                    for i, qty in enumerate(fb_quantities):
                        fb_distance = (
                            fallback_pts if i == 0 else fallback_pts * FALLBACK_TP2_MULTIPLIER
                        )
                        unified_targets.insert(
                            i,
                            {
                                "points": fb_distance,
                                "quantity": qty,
                                "level": "fallback",
                                "origin": "auto",
                                "status": "pending",
                            },
                        )
                    fb_desc = ", ".join(
                        f"{q}x @ {fallback_pts if i == 0 else fallback_pts * FALLBACK_TP2_MULTIPLIER:.0f}pts"
                        for i, q in enumerate(fb_quantities)
                    )
                    log_info(
                        f"Fallback TP: nearest KL at {nearest_kl_pts}pts "
                        f"(> {fallback_pts}pts), using [{fb_desc}]"
                        if nearest_kl_pts
                        else f"Fallback TP: no KL targets, using [{fb_desc}]"
                    )

            # Top-up: if KL resolution gave fewer real targets than
            # max_targets and fallback_pts is configured, fill missing slots
            # with fallback-distance targets so we don't fall through to the
            # +1000/+1500 placeholder pads downstream.
            fb_raw = tp_settings.get("fallback_pts")
            if unified_targets and isinstance(fb_raw, (int, float)) and fb_raw > 0:
                top_up_with_fallback(
                    unified_targets,
                    trade_quantity=trade_quantity,
                    kl_max_targets=kl_max_targets,
                    kl_distribution=kl_distribution,
                    kl_spacing=kl_spacing,
                    fallback_pts=float(fb_raw),
                    origin="auto",
                )

            # Add remainder target: anchored to last KL target, or entry if none
            remainder = tp_settings.get("remainder")
            if remainder and isinstance(remainder, dict) and remainder.get("enabled"):
                raw_pts = remainder.get("points", 40.0)
                remainder_points = float(raw_pts) if isinstance(raw_pts, (int, float)) else 40.0
                kl_distances = [
                    t["points"] for t in unified_targets if t.get("level") != "remainder"
                ]
                unified_targets.append(
                    {
                        "points": compute_remainder_points(remainder_points, kl_distances),
                        "quantity": 0,  # 0 = all remaining
                        "level": "remainder",
                        "origin": "auto",
                        "status": "pending",
                    }
                )

        # Tick-round KL TP target prices and recompute points from entry
        from utils.instruments import round_price_for_ticker

        for t in unified_targets:
            if "level_price" in t:
                rounded_lp = round_price_for_ticker(t["level_price"], ticker)
                t["level_price"] = rounded_lp
                t["points"] = abs(rounded_lp - float(entry_price))

        # Tick-round stop loss price
        if exit_settings_resolved:
            sl = exit_settings_resolved.get("stop_loss")
            if isinstance(sl, dict):
                sl_price = sl.get("price")
                if sl_price is not None:
                    sl["price"] = round_price_for_ticker(float(sl_price), ticker)

        # Sort targets by points ascending (closest first)
        unified_targets.sort(key=lambda t: t["points"])

        # Store targets in exit_settings
        if exit_settings_resolved is not None and unified_targets:
            exit_settings_resolved["targets"] = unified_targets

        if extra_exit_settings:
            if exit_settings_resolved is None:
                exit_settings_resolved = {}
            if "targets" in extra_exit_settings:
                exit_settings_resolved["targets"] = cast(
                    list[TargetDict], extra_exit_settings["targets"]
                )
            if "sma_exit" in extra_exit_settings:
                exit_settings_resolved["sma_exit"] = cast(
                    dict[str, object], extra_exit_settings["sma_exit"]
                )
            if "stale_trade_be" in extra_exit_settings:
                if "time_based" not in exit_settings_resolved:
                    exit_settings_resolved["time_based"] = {"enabled": True}
                exit_settings_resolved["time_based"]["stale_trade_be"] = cast(
                    dict[str, object], extra_exit_settings["stale_trade_be"]
                )
        # Bracket invariant: every trade requires a stop and exactly 2 qty>0 TPs.
        # Pad with placeholders when the profile/flow produced fewer than 2 real TPs.
        # Enforce at live-trade creation time only — backtests run on the Python
        # exit path and don't need the 4-leg bracket shape on disk.
        if self._ibkr and not backtest_run_id:
            if exit_settings_resolved is None:
                raise ValueError(
                    "Bracket invariant: exit_settings required for live trades "
                    "(missing stop_loss + TP targets)"
                )
            exit_settings_resolved = cast(
                ExitSettingsDict,
                enforce_bracket_invariant(
                    cast(dict[str, object], exit_settings_resolved), trade_quantity
                ),
            )
        elif backtest_run_id is not None and exit_settings_resolved is not None:
            # Backtest parity: distribute trade_quantity across the resolved TP legs
            # so every contract is covered, matching the live bracket. Without this,
            # an N>2 trade whose TP qtys sum to < N left the surplus contracts with
            # no target — they rode to forced-flat, inflating backtest P&L (the qty>2
            # bug). Stop handling is the monitor's job in backtest, so we skip the
            # full invariant's stop-price requirement and only normalize targets.
            _bt_targets = exit_settings_resolved.get("targets")
            if isinstance(_bt_targets, list) and _bt_targets:
                exit_settings_resolved["targets"] = pad_targets_with_placeholders(
                    _bt_targets, trade_quantity
                )

        exit_settings_json = json.dumps(exit_settings_resolved) if exit_settings_resolved else None

        # Capture config snapshot for audit trail (exit_settings is the source of truth)
        profile_config_service = get_profile_config_service()
        max_open_contracts_rth = 1  # Default if no profile service
        max_open_contracts_overnight = None
        if profile_config_service:
            try:
                management = await profile_config_service.get_management_settings()
                max_open_contracts_rth = management.max_open_contracts_rth
                max_open_contracts_overnight = management.max_open_contracts_overnight
            except Exception:  # noqa: BLE001 - graceful fallback to default
                pass  # Use default if profile lookup fails

        # Per-trade snapshots of management caps + resolved exit settings are
        # not persisted alongside the trade — backtests rely on the
        # backtest_runs.config_snapshot row, and live trades read live config.
        _ = (max_open_contracts_rth, max_open_contracts_overnight)

        # Determine if this is a manual trade
        is_manual = trade_alert_qualification_id is None

        # Resolve IBKR contract ticker (e.g., "MNQM6") for live trades
        contract_ticker: str | None = None
        if self._ibkr and not backtest_run_id:
            contract_ticker = self._ibkr.get_contract_ticker(ticker)

        # Live broker path: start at 'pending'; on_entry_fill promotes to
        # 'open' on confirmed fill. Backtest / paper-no-IBKR: 'open' now
        # because no fill callback will run.
        initial_status: Literal["pending", "open"] = (
            "pending" if (self._ibkr and not backtest_run_id) else "open"
        )

        # The qualification trace lives on trade_alert_qualifications, not
        # on the trade row.
        trade_data: TradeCreateInput = {
            "ticker": ticker,
            "trading_account": account_name,
            "direction": direction,
            "entry_price": entry_price,
            "quantity": trade_quantity,
            "trade_alert_qualification_id": trade_alert_qualification_id,
            "manual": is_manual,
            "exit_settings": exit_settings_json,
            "opened_at": simulation_timestamp,
            "backtest_run_id": UUID(backtest_run_id) if backtest_run_id else None,
            "alert_source": alert.get("source"),
            "contract_ticker": contract_ticker,
            "status": initial_status,
        }

        # Create trade via repository
        # All trades (backtest or live) use create_trade(). The backtest_run_id
        # field distinguishes backtest trades - no special upsert logic needed.
        trade = await self.trade_repo.create_trade(trade_data)

        # Backfill closed_by_ref on DC exits now that we know the new trade ID
        if direction_change_ids:
            new_trade_ref = f"trade:{trade['id']}"
            await self.trade_repo.set_closed_by_ref(direction_change_ids, new_trade_ref)

        # Place broker orders if live trading is enabled (not backtest, not paper)
        if self._ibkr and not backtest_run_id:
            sl_for_broker: StopLossSettingsDict | None = (
                exit_settings_resolved.get("stop_loss") if exit_settings_resolved else None
            )
            stop_price_for_broker = (
                sl_for_broker.get("price") if isinstance(sl_for_broker, dict) else None
            )
            entry_oid = await self._place_broker_orders_for_trade(
                trade, stop_price_for_broker, entry_limit_price=entry_limit_price
            )
            if entry_oid is None:
                # BracketController cancels the trade row on every failure
                # path that returns None (build error, placement failure,
                # phantom-open precondition). Raise to abort the
                # open_trade call up the stack.
                raise ValueError("Broker entry order failed — trade cancelled")

            # Re-read trade so callers see any trade-level updates the
            # bracket controller made (e.g. status flip on entry fill).
            updated_trade = await self.trade_repo.get_trade_by_id(trade["id"])
            if updated_trade:
                trade = updated_trade

            # Link any orphaned fills that arrived before order IDs were persisted
            # (race condition: fill callback fires before submit_bracket returns).
            linked = await self.repos.ibkr_executions.link_orphaned_fills(
                trade["id"], [entry_oid], trade["opened_at"]
            )
            if linked:
                log_info(f"Linked {linked} orphaned fill(s) to trade {trade['id']}")

        # Log the trade with exit_settings info
        stop_price: Optional[float] = None
        target_price: Optional[float] = None
        if exit_settings_resolved:
            sl_log: StopLossSettingsDict | None = exit_settings_resolved.get("stop_loss")
            sl_price = sl_log.get("price") if isinstance(sl_log, dict) else None
            if sl_price is not None:
                stop_price = float(sl_price)
            take_profit = exit_settings_resolved.get("take_profit")
            if take_profit and isinstance(take_profit, dict):
                static_price = take_profit.get("static_price")
                if isinstance(static_price, (int, float)):
                    target_price = float(static_price)

        # Key level TP targets for logging
        kl_tp_info = ""
        if kl_targets:
            parts = []
            for klt in kl_targets:
                parts.append(
                    f"{klt['level_name']} @ ${klt['target_price']:.2f} ({klt['target_points']:.1f}pts)"
                )
            kl_tp_info = f", KL TP: {'; '.join(parts)}"

        exit_info = ""
        if stop_price:
            exit_info += f", stop: ${stop_price:.2f}"
        if target_price:
            exit_info += f", target: ${target_price:.2f}"
        exit_info += kl_tp_info

        is_backtest = bool(backtest_run_id)
        ctx = exec_context_label(is_backtest=is_backtest, ibkr_mode=self._ibkr_mode)
        src_icon = source_icon(alert.get("source"))
        src_prefix = f"{src_icon} " if src_icon else ""
        alert_source = (alert.get("source") or "").upper()
        src_label = f"{alert_source} " if alert_source else ""
        trade_id_short = str(trade["id"])[:8]
        display_ticker = contract_ticker or ticker
        log_info(
            f"TradeOpenedEvent: [{trade_id_short}] {ctx} {src_prefix}{src_label}{display_ticker} {direction} @ ${entry_price:.2f}{exit_info}",
            "📈",
        )

        # Log to trade_logs table for debugging
        context_time = simulation_timestamp or datetime.now(pytz.UTC)
        logger = self._trade_logger

        # Log qualification summary first (if qualification data available)
        if qualification_result:
            await logger.log_qualification_summary(
                trade_id=trade["id"],
                source=alert.get("source") or "MANUAL",
                ticker=contract_ticker or ticker,
                direction=direction,
                tags=qualification_result.tags or [],
                context_time=context_time,
                nearest_support=qualification_result.nearest_support,
                nearest_resistance=qualification_result.nearest_resistance,
            )

        await logger.log_trade_opened(
            trade_id=trade["id"],
            ticker=contract_ticker or ticker,
            direction=direction,
            entry_price=float(entry_price),
            stop_price=stop_price,
            target_price=target_price,
            context_time=context_time,
        )

        if signal_entry_price is not None:
            slip_pts = float(entry_price) - signal_entry_price
            await logger.log(
                trade_id=trade["id"],
                message=(
                    f"BT ENTRY SLIP: signal=${signal_entry_price:.2f} → "
                    f"fill=${float(entry_price):.2f} ({slip_pts:+.2f} pts)"
                ),
                context_time=context_time,
            )

        # Log KL TP targets to trade_logs (resolved earlier, deferred until trade exists)
        if kl_targets and unified_targets:
            level_targets = [
                t
                for t in unified_targets
                if t.get("origin") == "auto" and t.get("level") != "remainder"
            ]
            for i, lt in enumerate(level_targets, 1):
                price_str = f" (${lt['level_price']:.2f})" if lt.get("level_price") else ""
                await logger.log(
                    trade["id"],
                    f"TARGET {i}: {lt['level']} @ {lt['points']:.1f} pts{price_str}, qty={lt['quantity']}",
                    context_time,
                )

        # Publish TradeOpenedEvent (subscribers handle WebSocket broadcast, TTS, positions snapshot)
        # Skip during backtesting to avoid noise
        if not is_backtest:
            # Include alert metadata so frontend can add alert with has_trade=true
            # (replaces separate TradeAlertQualifiedEvent broadcast)
            alert_meta: dict[str, JsonValue] | None = None
            if alert_id:
                price_val = alert.get("price")
                alert_meta = {
                    "alert_id": str(alert_id),
                    "ticker": ticker,
                    "source": alert.get("source") or "",
                    "message": alert.get("message") or "",
                    "direction": direction,
                    "price": float(price_val) if price_val is not None else None,
                    "icons": alert.get("icons") or "",
                    "qualification_details": cast(
                        dict[str, JsonValue], qualification_result.to_dict()
                    )
                    if qualification_result
                    else None,
                }

            await get_event_bus().publish(
                "TradeOpenedEvent",
                TradeOpenedEvent(
                    trade=trade,
                    timestamp=simulation_timestamp or datetime.now(pytz.UTC),
                    time_context=time_context,
                    alert_source=alert.get("source"),
                    alert_metadata=alert_meta,
                ),
            )

        return trade

    # =========================================================================
    # PRIVATE - Broker Order Helpers
    # =========================================================================

    async def _place_broker_orders_for_trade(
        self,
        trade: TradeRow,
        stop_price: Optional[float],
        entry_limit_price: Optional[float] = None,
    ) -> Optional[int]:
        """Place the entry (parent) order via the BracketController.

        Phase 1 of the two-phase submit. Stop and TP orders are placed
        AFTER the parent fills, by BracketController.on_entry_fill (driven
        by the fill listener). This call returns as soon as the parent
        is acknowledged by the broker.

        The trade's exit_settings.targets must already contain exactly
        2 qty>0 entries (invariant enforced upstream); they are read back
        by the controller when phase 2 runs.

        Returns:
            entry_order_id on success, None on failure.
        """
        if not self._ibkr or not self._ibkr.is_connected() or self.bracket is None:
            log_warning("Cannot place broker orders: IBKR not connected")
            return None

        trade_id = trade["id"]

        # Defensive invariant check — confirm the trade has 2 qty>0 targets so
        # phase 2 won't fail when the controller builds exits from exit_settings.
        exit_raw = trade.get("exit_settings")
        if isinstance(exit_raw, str):
            exit_raw = json.loads(exit_raw)
        if not isinstance(exit_raw, dict):
            raise ValueError(f"Trade {trade_id} missing exit_settings for bracket placement")
        targets_list = cast(list[TargetDict], exit_raw.get("targets") or [])
        qty_targets = [
            t for t in targets_list if isinstance(t, dict) and int(t.get("quantity", 0)) > 0
        ]
        if len(qty_targets) != 2:
            raise ValueError(
                f"Bracket invariant violated at placement time: trade {trade_id} has "
                f"{len(qty_targets)} qty>0 targets, expected 2. exit_settings must be "
                f"normalized via enforce_bracket_invariant before this call."
            )

        if stop_price is None or float(stop_price) <= 0:
            raise ValueError(
                f"Trade {trade_id}: stop_price required for bracket placement (got {stop_price})"
            )

        if not await self._guard_open_against_ibkr_position(
            trade_id, trade["ticker"], trade["direction"], int(trade["initial_quantity"])
        ):
            return None

        return await self.bracket.submit_bracket(
            trade, stop_price=float(stop_price), entry_limit_price=entry_limit_price
        )

    async def _guard_open_against_ibkr_position(
        self,
        trade_id: UUID,
        ticker: str,
        direction: str,
        quantity: int,
    ) -> bool:
        """Block a new entry if IBKR holds an opposite-direction position.

        Symmetric to ``_guard_close_against_ibkr_position``: closing must be
        position-reducing; opening must be position-extending (or starting from
        flat). If a residual or phantom position exists in the opposite direction,
        opening would silently net it out — the user's "long 2" would arrive at
        IBKR as "+2 against an existing -10 short", leaving a -8 net the user
        didn't ask for. Block and notify so the operator can investigate before
        retrying.

        Failure to query IBKR is treated as safe-to-proceed; the reconciler is
        the long-running net for that gap.
        """
        if not self._ibkr or not self._ibkr.is_connected():
            return True

        ibkr_qty = await self._ibkr_position_qty(ticker)
        if ibkr_qty is None:
            return True  # query failed — reconciler is the long-running net

        if not self._holds_opposing(direction, ibkr_qty):
            return True

        msg = (
            f"Open-position guard ABORTED entry for trade {trade_id} ({ticker}): "
            f"trying to open {direction} {quantity} but IBKR holds {ibkr_qty:+d} "
            f"(opposite direction). Reconcile before retrying."
        )
        log_error(msg)
        await self._trade_logger.log_broker_error(trade_id, "open guard", msg)
        notify(
            f"CRITICAL: trade open blocked for {str(trade_id)[:8]} ({ticker}) — "
            f"IBKR holds {ibkr_qty:+d} (opposite of {direction}). "
            f"Investigate before retrying."
        )
        # The trade row was created 'pending' before this broker placement, and
        # the guard aborts before any IBKR order is sent. Cancel the row so it
        # doesn't linger as a phantom 'pending' with no brackets behind it.
        await self.trade_repo.cancel_trade(trade_id, status="cancelled")
        return False

    async def _ibkr_position_qty(self, ticker: str) -> Optional[int]:
        """Net IBKR position for ``ticker`` (signed); 0 if flat.

        Returns None when the broker query fails — callers treat that as
        "proceed", deferring to the reconciler rather than blocking on a
        transient query error.
        """
        if self._ibkr is None:
            return None
        try:
            positions = await self._ibkr.get_positions()
        except Exception as e:  # noqa: BLE001 - must not block on query failure
            log_warning(f"IBKR position query failed for {ticker} ({e})")
            return None
        for pos in positions:
            if pos.get("ticker") == ticker:
                return int(pos.get("quantity", 0))
        return 0

    @staticmethod
    def _holds_opposing(direction: str, ibkr_qty: int) -> bool:
        """True when IBKR's net position is opposite the requested direction."""
        is_long = direction in ("bullish", "long")
        return (is_long and ibkr_qty < 0) or (not is_long and ibkr_qty > 0)

    async def _await_ibkr_flat_for_direction_change(self, ticker: str, direction: str) -> None:
        """Block until IBKR no longer holds an opposing-direction position.

        Direction-change closure places a Path-3 MKT exit on the opposing trade
        and returns immediately — the fill (and the resulting flat position at
        IBKR) lands a few seconds later via the execDetails handler. Opening the
        new entry before that confirmation trips ``_guard_open_against_ibkr_position``
        (which sees the not-yet-closed opposite position) and aborts the entry:
        the long closes but the short never opens, leaving the account flat
        instead of short (2026-06-02 HTFPVTSWP-after-FVGREV incident).

        Poll until the opposing side clears or the timeout elapses. On timeout we
        fall through; the guard inside ``_place_broker_orders_for_trade`` is the
        backstop that refuses (and cleans up) a genuinely-stuck open.
        """
        if not self._ibkr or not self._ibkr.is_connected():
            return

        loop = asyncio.get_running_loop()
        deadline = loop.time() + DIRECTION_CHANGE_FLAT_TIMEOUT_S
        while True:
            ibkr_qty = await self._ibkr_position_qty(ticker)
            if ibkr_qty is None or not self._holds_opposing(direction, ibkr_qty):
                return
            if loop.time() >= deadline:
                log_warning(
                    f"Direction-change close for {ticker} not confirmed flat at IBKR "
                    f"within {DIRECTION_CHANGE_FLAT_TIMEOUT_S:.0f}s (still holds "
                    f"{ibkr_qty:+d}) — proceeding to open guard."
                )
                return
            await asyncio.sleep(DIRECTION_CHANGE_FLAT_POLL_S)

    async def _cancel_broker_orders_for_trade(
        self,
        trade: TradeRow,
        *,
        reason: str,
    ) -> bool:
        """Close all live brackets via BracketController.request_close.

        Per-bracket cancels of TPs and SLs, then a single combined market exit
        for the remaining position. Returns True on success, False on failure
        (the trade stays in 'closing'; reconciler retries).

        `reason` labels the Path-3 close (`'eod_close'`, `'operator_close'`,
        `'daily_loss_cb'`, etc.); written to `keryx_orders.exit_reason` on
        the exit leg and read by the fill handler.
        """
        if not self._ibkr or not self._ibkr.is_connected() or self.bracket is None:
            return True  # Not connected — nothing to cancel, proceed with DB close

        if not await self.trade_repo.trade_has_brackets(trade["id"]):
            return True

        trade_id = trade["id"]
        ticker = trade["ticker"]
        direction = trade["direction"]
        qty_val = trade.get("remaining_quantity")
        quantity: int = qty_val if qty_val is not None else trade["initial_quantity"]

        # SAFETY: if Keryx already shows remaining=0 (every bracket SL/TP fill
        # has been processed and decremented), the position is flat in our view
        # and there is nothing for us to send to IBKR. IBKR's native bracket
        # cleanup has already cancelled siblings on each fill. Sending a market
        # order here would race ahead of IBKR's settlement and could open a
        # fresh opposing position — the failure mode that produced the
        # 2026-05-08 trade 3dc801cd naked-short incident.
        # NOTE: this is the structural enforcement of the "no naked position"
        # invariant. Any change to this branch must update the invariant test
        # in test_bracket_invariants.py.
        if quantity <= 0:
            log_info(
                f"_cancel_broker_orders_for_trade: trade {trade_id} remaining=0 — "
                f"skipping broker dance (IBKR brackets already cleaned up)"
            )
            return True

        # Run the position-direction guard BEFORE cancelling protective orders.
        # Aborting after cancellation would leave the trade open without stop/TP.
        if not await self._guard_close_against_ibkr_position(
            trade_id, ticker, direction, quantity, "manual close"
        ):
            return False

        return await self.bracket.request_close(trade, exit_reason=reason)

    async def _guard_close_against_ibkr_position(
        self,
        trade_id: UUID,
        ticker: str,
        direction: str,
        quantity: int,
        context: str,
    ) -> bool:
        """
        Verify that closing `quantity` contracts won't flip net IBKR position
        past zero. Returns True when it is safe to send the close order.

        Two-stage check:
          1. Keryx-side: are there any bracket fills in our ledger that
             haven't been reflected on the bracket row yet (handle_sl_fill /
             handle_tp_fill mid-flight, or a missed event)? If yes, abort —
             the brackets are processing themselves and a Keryx-issued close
             on top would race them.
          2. Broker-side: does IBKR's portfolio show enough position for this
             close to be position-reducing? If not, abort and notify.

        Stage 1 closes the IBKR-portfolio-cache-lag race window structurally:
        even if get_positions() returns stale qty, our own ledger will see
        the bracket fill rows and block. That race opened the 2026-05-08
        trade 3dc801cd naked-short incident — at the moment the legacy
        guard ran, IBKR's portfolio still showed +1 or +2 even though both
        bracket SLs had just filled, so the guard approved a SELL 2 that
        landed on a flat book and opened a fresh -2 short.

        Failure to query IBKR is treated as ABORT (changed from the prior
        proceed-on-failure default). A close that we can't verify is safer
        deferred to the next reconciler tick than fired blind.
        """
        if not self._ibkr or not self._ibkr.is_connected():
            return True

        # Stage 1: Keryx-side unreflected bracket fills check.
        # If a bracket fill exists in our ledger but the owning bracket isn't
        # yet 'closed', the per-bracket handler is mid-flight (or dropped).
        # Don't race it.
        try:
            unreflected = await self.repos.ibkr_executions.find_unreflected_bracket_fills(trade_id)
        except Exception as e:  # noqa: BLE001
            log_error(
                f"Position guard ({context}): unreflected-fills check failed for "
                f"trade {trade_id}: {e}. ABORTING — refusing to close on uncertain ledger state."
            )
            await self._trade_logger.log_broker_error(
                trade_id, context, f"unreflected-fills check failed: {e}"
            )
            return False
        if unreflected:
            order_ids = sorted({str(f.get("ibkr_order_id")) for f in unreflected})
            msg = (
                f"Position guard ABORTED {context} for trade {trade_id}: "
                f"{len(unreflected)} bracket fill(s) on order_ids={order_ids} are "
                f"recorded in ibkr_executions but the owning bracket(s) are "
                f"not yet in a terminal state. Per-bracket handler is mid-flight "
                f"or was dropped. Closing on top would risk over-sell."
            )
            log_error(msg)
            await self._trade_logger.log_broker_error(trade_id, context, msg)
            return False

        # Stage 2: broker-side portfolio check.
        try:
            positions = await self._ibkr.get_positions()
        except Exception as e:  # noqa: BLE001
            # Conservative change vs. legacy: query failure now ABORTS rather
            # than proceeds. A close we can't verify is unsafe by default.
            log_error(
                f"Position guard ({context}): IBKR get_positions failed for "
                f"trade {trade_id}: {e}. ABORTING — refusing to close blind."
            )
            await self._trade_logger.log_broker_error(
                trade_id, context, f"IBKR position query failed: {e}"
            )
            return False

        ibkr_qty = 0
        for pos in positions:
            if pos.get("ticker") == ticker:
                ibkr_qty = int(pos.get("quantity", 0))
                break

        is_long = direction in ("bullish", "long")
        available = ibkr_qty if is_long else -ibkr_qty
        if available >= quantity:
            return True

        msg = (
            f"Position-direction guard ABORTED {context} for trade {trade_id} ({ticker}): "
            f"would close {quantity} but IBKR holds {ibkr_qty} "
            f"(available={available}, direction={direction})"
        )
        log_error(msg)
        await self._trade_logger.log_broker_error(trade_id, context, msg)
        notify(
            f"CRITICAL: {context} blocked for trade {str(trade_id)[:8]} ({ticker}) — "
            f"Keryx wanted to close {quantity}, IBKR holds {ibkr_qty}. Investigate before retrying."
        )
        return False

    # =========================================================================
    # PRIVATE - Helpers
    # =========================================================================

    async def _resolve_exit_settings(
        self, entry_price: float, direction: str, profile_name: str, alert_source: Optional[str]
    ) -> ExitSettingsDict | None:
        """
        Resolve the firing source's own exit settings from the profile,
        converting stop_loss.initial (points) to stop_loss.price (absolute)
        using entry_price and direction.

        Each trade-opening source (FVGREV, LRCTAG, HTFPVTSWP) owns its exit
        settings under qualification.alert_types — there is no global template.
        Returns None for an unknown/manual source (caller must supply exits).
        """
        profile = await self.repos.trading_profiles.get_by_name(profile_name)
        if not profile:
            raise ValueError(f"Profile '{profile_name}' not found")

        validated = ProfileSettings.model_validate(profile["settings"])
        exit_settings = validated.qualification.alert_types.exit_settings_for_source(alert_source)
        if exit_settings is None:
            return None
        return self._resolve_exit_settings_from_config(exit_settings, entry_price, direction)

    def _resolve_exit_settings_from_config(
        self,
        exit_settings: ExitSettings | ExitSettingsDict | None,
        entry_price: float,
        direction: str,
        time_context: Optional[TimeContext] = None,
    ) -> ExitSettingsDict | None:
        """
        Get exit settings config for storage, resolving stop_loss.initial (points)
        to stop_loss.price (absolute) using entry_price and direction.

        When atr_scale is configured on the stop loss, the stop distance is computed
        as max(floor, factor * session_ATR) instead of using the fixed initial value.

        Args:
            exit_settings: ExitSettings model, raw dict (from config_snapshot JSONB), or None
            entry_price: Trade entry price for stop price resolution
            direction: Trade direction for stop price resolution
            time_context: For ATR-scaled stops (backtest provides this, live may be None)

        Returns:
            Exit settings dict, or None if empty
        """
        if not exit_settings:
            return None

        # Preserve fields before Pydantic validation drops them (ExitSettings model
        # doesn't have targets or sma_exit, so they'd be lost during model_validate)
        pre_resolved_targets: list[TargetDict] | None = None
        pre_sma_exit: dict[str, object] | None = None
        if isinstance(exit_settings, dict):
            pre_resolved_targets = exit_settings.get("targets")
            pre_sma_exit = exit_settings.get("sma_exit")

        # Normalize: always work with the typed model
        if not isinstance(exit_settings, ExitSettings):
            exit_settings = ExitSettings.model_validate(exit_settings)

        resolved: ExitSettingsDict = {}

        if exit_settings.stop_loss:
            sl: StopLossSettingsDict = {}
            if exit_settings.stop_loss.initial is not None:
                stop_points = exit_settings.stop_loss.initial
                # ATR-scaled stop: max(floor, factor * session_ATR)
                atr_cfg = exit_settings.stop_loss.atr_scale
                if atr_cfg and time_context:
                    session_atr = time_context.get_session_atr(
                        period=atr_cfg.period, min_bars=atr_cfg.min_bars
                    )
                    if session_atr is not None:
                        floor = atr_cfg.floor if atr_cfg.floor is not None else stop_points
                        atr_stop = atr_cfg.factor * session_atr
                        stop_points = max(floor, atr_stop)
                        log_debug(
                            f"ATR-scaled stop: factor={atr_cfg.factor} × "
                            f"session_ATR={session_atr:.1f} = {atr_stop:.1f}pts, "
                            f"floor={floor:.1f}, resolved={stop_points:.1f}pts"
                        )
                is_long = direction in ("long", "bullish")
                sl["price"] = entry_price - stop_points if is_long else entry_price + stop_points
                sl["level"] = "Profile"
            elif exit_settings.stop_loss.price is not None:
                # Already-resolved absolute price (e.g., from manual trades)
                sl["price"] = exit_settings.stop_loss.price
            if exit_settings.stop_loss.level:
                sl["level"] = exit_settings.stop_loss.level
            if exit_settings.stop_loss.tighter:
                tighter_dump = exit_settings.stop_loss.tighter.model_dump()
                # ATR-scaled tighter stop: max(floor, factor * session_ATR)
                tighter_atr = exit_settings.stop_loss.tighter.atr_scale
                if tighter_atr and time_context:
                    session_atr = time_context.get_session_atr(
                        period=tighter_atr.period, min_bars=tighter_atr.min_bars
                    )
                    if session_atr is not None:
                        floor = (
                            tighter_atr.floor
                            if tighter_atr.floor is not None
                            else exit_settings.stop_loss.tighter.stop_points
                        )
                        atr_tighter = tighter_atr.factor * session_atr
                        # An ATR-scaled tighter stop is a loss-side protective
                        # distance. Store it NEGATIVE so it matches the signed
                        # stop_points convention (+ = profit, - = loss) the monitor
                        # applies as entry + stop_points. floor is a positive
                        # magnitude (validator enforces >= 0 when atr_scale is set).
                        tighter_dump["stop_points"] = -max(floor, atr_tighter)
                        log_debug(
                            f"ATR-scaled tighter stop: factor={tighter_atr.factor} × "
                            f"session_ATR={session_atr:.1f} = {atr_tighter:.1f}pts, "
                            f"resolved={tighter_dump['stop_points']:.1f}pts (loss-side)"
                        )
                # Drop atr_scale from stored dict — it's config, not runtime state
                tighter_dump.pop("atr_scale", None)
                sl["tighter"] = cast(TighterStopSettingsDict, tighter_dump)
            if exit_settings.stop_loss.stop_on_tp_points is not None:
                sl["stop_on_tp_points"] = exit_settings.stop_loss.stop_on_tp_points
            if sl:
                resolved["stop_loss"] = sl
        if exit_settings.take_profit:
            resolved["take_profit"] = cast(
                TakeProfitSettingsDict, exit_settings.take_profit.model_dump()
            )
        if exit_settings.time_based and exit_settings.time_based.enabled:
            resolved["time_based"] = exit_settings.time_based.model_dump()
        # EMATAG 8/21-cross exit — carry the config onto the trade so the monitor
        # can fire the Path-3 cross exit (mirrors sma_exit for BBREV).
        if exit_settings.ema_cross and exit_settings.ema_cross.enabled:
            resolved["ema_cross"] = cast("dict[str, object]", exit_settings.ema_cross.model_dump())

        # Restore pre-resolved targets (manual trades pass targets directly,
        # BBREV trades pass empty [] to suppress KL TP resolution)
        if pre_resolved_targets is not None:
            resolved["targets"] = pre_resolved_targets
        # Restore sma_exit (BBREV trades store this for pending order round-trip)
        if pre_sma_exit:
            resolved["sma_exit"] = pre_sma_exit

        return resolved if resolved else None

    async def _resolve_tentative_targets(
        self,
        exit_settings: ExitSettingsDict,
        entry_price: float,
        direction: str,
        ticker: str,
        trade_quantity: int,
        time_context: Optional[TimeContext] = None,
    ) -> None:
        """Resolve key-level TP targets for pending orders (tentative).

        Same resolution as _create_trade but marks targets as origin='tentative'
        so the UI can show them as provisional. Targets are re-resolved at fill time.
        Mutates exit_settings in place.
        """
        tp_settings = exit_settings.get("take_profit") if exit_settings else None
        if not isinstance(tp_settings, dict):
            return

        kl_config = tp_settings.get("key_level")
        if not kl_config or not isinstance(kl_config, dict) or not kl_config.get("enabled"):
            return

        # Already has resolved targets (explicit manual targets)
        if exit_settings.get("targets"):
            return

        from ._zone_health_tracker import get_zone_health_tracker

        # Get levels and zones
        if time_context:
            kl_levels = time_context.get_levels(ticker)
            from ._zone_health_tracker import get_excluded_zone_ids

            kl_zones: list[ZoneLikeDict] = [
                cast(ZoneLikeDict, z)
                for z in time_context.get_active_zones(
                    ticker, excluded_ids=get_excluded_zone_ids(ticker)
                )
            ]
        else:
            kl_levels = await self.repos.levels.get_levels_as_dict(ticker)
            kl_zones = [
                cast(ZoneLikeDict, dict(z))
                for z in await self.repos.zones.get_current_zones(ticker)
            ]

        # Inject zone health
        tracker = get_zone_health_tracker(ticker)
        if tracker:
            health_map = tracker.get_health_map()
            for zone in kl_zones:
                zt = float(zone.get("top", zone.get("top_price", 0)))
                zb = float(zone.get("bottom", zone.get("bottom_price", 0)))
                key = (zt, zb)
                if key in health_map:
                    zone["health"] = health_map[key]

        min_distance = float(tp_settings.get("min_level_distance_points", 20.0))
        kl_max_targets = int(kl_config.get("max_targets", 1))
        kl_distribution = kl_config.get("distribution", [100])
        kl_spacing = float(kl_config.get("min_target_spacing", 15.0))
        trading_date = (
            time_context.current_time.date()
            if time_context and time_context.current_time
            else today_pt()
        )

        kl_targets = resolve_key_level_targets(
            levels=kl_levels,
            entry_price=entry_price,
            direction=direction,
            min_profit_points=min_distance,
            current_date=trading_date,
            zones=kl_zones,
            ticker=ticker,
            max_targets=kl_max_targets,
            min_target_spacing=kl_spacing,
        )

        unified_targets: list[TargetDict] = []
        if kl_targets:
            quantities = distribute_contracts(
                initial_qty=trade_quantity,
                distribution=kl_distribution,
                num_found=len(kl_targets),
            )
            for kl_target, qty in zip(kl_targets, quantities, strict=False):
                clean_level = _strip_fvg_price_suffix(kl_target.get("level_name", "key_level"))
                target_dict: TargetDict = {
                    "points": float(kl_target["target_points"]),
                    "quantity": qty,
                    "level": clean_level,
                    "origin": "tentative",
                    "status": "pending",
                    "level_price": float(kl_target.get("level_price", kl_target["target_price"])),
                }
                if kl_target.get("tvid"):
                    target_dict["tvid"] = kl_target["tvid"]
                unified_targets.append(target_dict)

        # Fallback TP for tentative targets (same logic as _create_trade)
        fallback_pts = tp_settings.get("fallback_pts")
        if fallback_pts and isinstance(fallback_pts, (int, float)):
            fallback_pts = float(fallback_pts)
            nearest_kl_pts = min(
                (t["points"] for t in unified_targets if t.get("level") != "remainder"),
                default=None,
            )
            if nearest_kl_pts is None or nearest_kl_pts > fallback_pts:
                unified_targets = [t for t in unified_targets if t.get("level") == "remainder"]
                fb_quantities = distribute_contracts(
                    initial_qty=trade_quantity,
                    distribution=kl_distribution,
                    num_found=kl_max_targets,
                )
                for i, qty in enumerate(fb_quantities):
                    fb_distance = fallback_pts if i == 0 else fallback_pts * FALLBACK_TP2_MULTIPLIER
                    unified_targets.insert(
                        i,
                        {
                            "points": fb_distance,
                            "quantity": qty,
                            "level": "fallback",
                            "origin": "tentative",
                            "status": "pending",
                        },
                    )

        # Top-up: see _create_trade for rationale. Same fix at the tentative
        # callsite so pending-trade exit_settings don't carry +1500 placeholders.
        fb_raw = tp_settings.get("fallback_pts")
        if unified_targets and isinstance(fb_raw, (int, float)) and fb_raw > 0:
            top_up_with_fallback(
                unified_targets,
                trade_quantity=trade_quantity,
                kl_max_targets=kl_max_targets,
                kl_distribution=kl_distribution,
                kl_spacing=kl_spacing,
                fallback_pts=float(fb_raw),
                origin="tentative",
            )

        # Add remainder target
        remainder = tp_settings.get("remainder")
        if remainder and isinstance(remainder, dict) and remainder.get("enabled"):
            raw_pts = remainder.get("points", 40.0)
            remainder_points = float(raw_pts) if isinstance(raw_pts, (int, float)) else 40.0
            kl_distances = [t["points"] for t in unified_targets if t.get("level") != "remainder"]
            unified_targets.append(
                {
                    "points": compute_remainder_points(remainder_points, kl_distances),
                    "quantity": 0,
                    "level": "remainder",
                    "origin": "tentative",
                    "status": "pending",
                }
            )

        # Tick-round and store
        if unified_targets:
            from utils.instruments import round_price_for_ticker

            for t in unified_targets:
                if "level_price" in t:
                    rounded_lp = round_price_for_ticker(t["level_price"], ticker)
                    t["level_price"] = rounded_lp
                    t["points"] = abs(rounded_lp - entry_price)
            unified_targets.sort(key=lambda t: t["points"])
            exit_settings["targets"] = unified_targets

    def _parse_time(self, time_str: str) -> time:
        """Parse HH:MM string to time object."""
        parts = time_str.split(":")
        return time(int(parts[0]), int(parts[1]))

    def _now(self) -> datetime:
        """Get current time in configured timezone."""
        return datetime.now(self.tz)

    def _current_time(self) -> time:
        """Get current time (just time component)."""
        return self._now().time()

    # =========================================================================
    # PUBLIC API - Positions Snapshot (merged from PositionsService)
    # =========================================================================

    async def get_open_trades_filtered(self) -> list[TradeRowWithContext]:
        """
        Get all open trades (live + backtest) for WebSocket P&L updates.

        Returns:
            List of open trade rows
        """
        return await self.repos.trades.get_trades(["open"])

    async def _build_ticker_prices(self, today_date: date) -> dict[str, TickerPriceInfoDict]:
        """
        Build ticker_prices dict with current price and prior RTH close reference.

        Uses the prior RTH close from the levels table (KDL alert) as the
        reference for daily % change, matching TradingView's default behavior
        for continuous futures contracts (CME settlement ≈ RTH close).

        Returns dict like:
        {
            "SPX": {"current": 6957.37, "reference": 6940.25, "reference_type": "prior_rth_close"},
            "MES": {"current": 6987.75, "reference": 6970.50, "reference_type": "prior_rth_close"},
        }
        """
        tickers = ["SPX", "MES", "MNQ"]
        ticker_prices: dict[str, TickerPriceInfoDict] = {}

        for ticker in tickers:
            # Get current price
            current = None
            if self.price_provider:
                current = await self.price_provider.get_price(ticker)

            # Get prior RTH close from levels table (populated by KDL alert)
            # Check freshness: must be from last 4 calendar days
            reference: float | None = None
            close_row = await self.repos.levels.get_level_by_name(ticker, "prior_rth_close")
            if close_row is not None:
                created_at = close_row["created_at"]
                if isinstance(created_at, datetime):
                    age_days = (today_date - created_at.date()).days
                    if age_days <= 4:
                        reference = float(close_row["price"])

            ticker_prices[ticker] = {
                "current": current,
                "reference": reference,
                "reference_type": "prior_rth_close",
            }

        return ticker_prices

    async def get_positions_pnl_update(self) -> PositionsPnlUpdateDict:
        """
        Get lightweight P&L update for WebSocket broadcast.

        Returns only the frequently-changing fields for each position.
        Frontend merges these into existing state (REST API is authoritative for structure).

        Per CLAUDE-decisions.md: REST authoritative, WebSocket incremental.
        """
        try:
            trading_date = trading_date_for(now_pt())
            today_start, day_end = session_range_utc(trading_date)

            # Fetch open trades (uses backtest filtering)
            open_trades = await self.get_open_trades_filtered()

            # Batch-load partial exits for realized P&L
            trade_ids = [trade["id"] for trade in open_trades]
            exits_by_trade = await self.repos.trades.get_exits_for_trades(trade_ids)

            # Calculate P&L for each open position
            open_pnl_updates: list[PositionPnlUpdateEntryDict] = []
            for trade in open_trades:
                ticker = trade.get("ticker")
                if not ticker:
                    log_error(f"Trade {trade.get('id')} missing ticker, skipping P&L update")
                    continue

                remaining = trade.get("remaining_quantity")
                quantity: int = (
                    remaining if remaining is not None else (trade.get("initial_quantity") or 1)
                )
                entry_price = float(trade["entry_price"])

                current_price = entry_price
                if self.price_provider:
                    current_price = await self.price_provider.get_price(ticker) or entry_price
                if current_price == entry_price:
                    db_price = await self.repos.prices.get_ticker_price(ticker)
                    if db_price is not None:
                        current_price = db_price
                    else:
                        log_debug(
                            f"[PNL] No price found for {ticker}, using entry_price={entry_price}"
                        )

                pnl = compute_open_trade_pnl(
                    entry_price=entry_price,
                    current_price=current_price,
                    direction=trade.get("direction", "long"),
                    ticker=ticker,
                    remaining_qty=quantity,
                    partial_exits=exits_by_trade.get(trade["id"], []),
                    peak_pnl_pts=float(trade.get("peak_pnl_pts") or 0),
                    max_drawdown_pts=float(trade.get("max_drawdown_pts") or 0),
                )

                open_pnl_updates.append(
                    {
                        "id": str(trade["id"]),
                        "current_price": current_price,
                        "points": round(pnl.price_diff, 2),
                        "pnl_pct": round(pnl.pnl_pct, 2),
                        "pnl_dollars": round(pnl.total_dollars, 2),
                        "peak_pnl_pts": round(pnl.peak_pnl_pts, 2),
                        "peak_pnl_dollars": round(pnl.peak_pnl_dollars, 2),
                        "max_drawdown_pts": round(pnl.max_drawdown_pts, 2),
                        "max_drawdown_dollars": round(pnl.max_drawdown_dollars, 2),
                        "price_updated_at": datetime.now(pytz.UTC).isoformat(),
                    }
                )

            # Get non-backtest closed trades for today (live context)
            closed_trades = await self.repos.trades.get_non_backtest_trades(
                ["closed"], today_start, day_end, date_field="closed_at"
            )
            closed_count = len(closed_trades)

            # Sum P&L and points from the properly filtered closed trades
            from utils.instruments import get_trade_pnl_dollars

            closed_pnl_total = sum(get_trade_pnl_dollars(trade) for trade in closed_trades)
            closed_points_total = sum(float(t.get("pnl_points") or 0) for t in closed_trades)

            # Pending orders count
            pending_count = await self.trade_repo.count_pending_trades(today_start)

            # Calculate totals for summary (non-backtest only)
            non_bt_ids = {str(t["id"]) for t in open_trades if t.get("backtest_run_id") is None}
            open_pnl_total = sum(
                pos["pnl_dollars"] for pos in open_pnl_updates if pos["id"] in non_bt_ids
            )
            open_points_total = sum(
                pos["points"] for pos in open_pnl_updates if pos["id"] in non_bt_ids
            )

            # Build ticker_prices
            ticker_prices = await self._build_ticker_prices(trading_date)

            return {
                "open_positions": open_pnl_updates,  # Lightweight, for merging
                "closed_count": closed_count,
                "pending_count": pending_count,
                "summary": {
                    "open_count": len(non_bt_ids),
                    "closed_count": closed_count,
                    "pending_count": pending_count,
                    "total_pnl_dollars": round(open_pnl_total + closed_pnl_total, 2),
                    "total_points": round(open_points_total + closed_points_total, 2),
                },
                "ticker_prices": ticker_prices,
            }

        except Exception as e:
            log_error(f"Failed to get positions P&L update: {type(e).__name__}: {e}")
            raise
