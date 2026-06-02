"""
Dynamic Level Subscriber — updates open trades when short-period VWAPs change.

When rvw_d or 2dvw levels update (every 5-min bar), this subscriber:
1. Finds open trades with TP targets or stop loss anchored to the updated level
2. Recomputes points/price from the new VWAP value
3. Persists changes and notifies frontend via WebSocket
4. Modifies broker stop orders if applicable
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import TYPE_CHECKING, Callable, cast

import asyncpg
import pytz

from domain.types import StopLossSettingsDict, TargetDict, TradeRow
from events import LevelUpdatedEvent, TradeSettingsChangedEvent, get_event_bus
from utils.logger import log_debug, log_info, log_error

if TYPE_CHECKING:
    from services.trading import TradeService


class DynamicLevelSubscriber:
    """Updates open trade targets/stops when short-period VWAP levels change."""

    def __init__(
        self,
        get_db_pool: Callable[[], asyncpg.Pool | None],
        get_trading_engine: Callable[[], TradeService | None],
    ):
        self.get_db_pool = get_db_pool
        self.get_trading_engine = get_trading_engine

    async def handle(self, event: LevelUpdatedEvent) -> None:
        """Handle LevelUpdatedEvent: update matching targets/stops on open trades."""
        trading_engine = self.get_trading_engine()
        if not trading_engine:
            return

        try:
            open_trades = await trading_engine.get_open_trades(event.ticker)
        except Exception as e:  # noqa: BLE001
            log_error(f"DynamicLevel: failed to get open trades: {e}")
            return

        now_iso = datetime.now(pytz.UTC).isoformat()

        for trade in open_trades:
            try:
                await self._update_trade_if_needed(trade, event, now_iso, trading_engine)
            except Exception as e:  # noqa: BLE001 - per-trade isolation
                log_error(f"DynamicLevel: error updating trade {trade.get('id')}: {e}")

    async def _update_trade_if_needed(
        self,
        trade: TradeRow,
        event: LevelUpdatedEvent,
        now_iso: str,
        trading_engine: "TradeService",
    ) -> None:
        """Check and update a single trade's targets/stop for the level change."""
        exit_settings = trade.get("exit_settings")
        if not exit_settings:
            return

        if isinstance(exit_settings, str):
            exit_settings = json.loads(exit_settings)
        if not isinstance(exit_settings, dict):
            return

        entry_price = float(trade.get("entry_price", 0))
        if not entry_price:
            return

        direction = trade.get("direction", "long")
        is_long = direction in ("long", "bullish")
        trade_id = trade["id"]

        targets_changed = False
        stop_changed = False

        targets = cast(list[TargetDict], exit_settings.get("targets", []))
        for target in targets:
            if target.get("status") == "filled":
                continue
            if target.get("level") != event.level_name:
                continue

            new_points = event.new_price - entry_price if is_long else entry_price - event.new_price
            if new_points <= 0:
                # VWAP crossed entry — skip update (would be negative target)
                log_debug(
                    f"DynamicLevel: {event.level_name} crossed entry for trade "
                    f"{trade_id}, skipping target update"
                )
                continue

            target["points"] = round(new_points, 2)
            target["level_price"] = event.new_price
            target["level_updated_at"] = now_iso
            targets_changed = True

        sl = cast("StopLossSettingsDict | None", exit_settings.get("stop_loss"))
        if isinstance(sl, dict) and sl.get("level") == event.level_name:
            # Validate: for long, stop must be < entry; for short, > entry
            valid = (is_long and event.new_price < entry_price) or (
                not is_long and event.new_price > entry_price
            )
            if valid:
                sl["price"] = event.new_price
                sl["level_updated_at"] = now_iso
                stop_changed = True
            else:
                log_debug(
                    f"DynamicLevel: {event.level_name} stop would be wrong side "
                    f"of entry for trade {trade_id}, skipping"
                )

        if not targets_changed and not stop_changed:
            return

        if targets_changed:
            targets.sort(key=lambda t: t.get("points", 0))
            await trading_engine.trade_repo.update_trade_targets(trade_id, targets)
            log_info(
                f"DynamicLevel: updated {event.level_name} target on trade "
                f"{str(trade_id)[:8]} → {event.new_price:.2f}"
            )

        if stop_changed:
            await trading_engine.trade_repo.update_trade_stop_price(
                trade_id, event.new_price, event.level_name
            )
            log_info(
                f"DynamicLevel: updated {event.level_name} stop on trade "
                f"{str(trade_id)[:8]} → {event.new_price:.2f}"
            )

        # Push the changes through to the broker via a single bracket modify
        # request so each native bracket is only touched once per dynamic-level
        # update (in-place modify per leg, serialized through the controller).
        bracket = getattr(trading_engine, "bracket", None)
        if bracket is not None and await trading_engine.trade_repo.trade_has_brackets(trade_id):
            new_tp_prices: list[float] | None = None
            if targets_changed:
                qty_targets = [t for t in targets if int(t.get("quantity", 0)) > 0]
                new_tp_prices = [
                    float(t["level_price"]) for t in qty_targets if t.get("level_price") is not None
                ]
                if len(new_tp_prices) != len(qty_targets):
                    new_tp_prices = None  # bail out — won't issue a partial modify
            new_stop = event.new_price if stop_changed else None
            if new_stop is not None or new_tp_prices is not None:
                try:
                    await bracket.request_modify(
                        trade_id,
                        new_stop_price=new_stop,
                        new_tp_prices=new_tp_prices,
                        log_label="dynamic level",
                    )
                except Exception as e:  # noqa: BLE001
                    log_error(f"DynamicLevel: bracket modify failed for trade {trade_id}: {e}")

        updated_trade = await trading_engine.trade_repo.get_trade_by_id(trade_id)
        if updated_trade:
            await get_event_bus().publish(
                "TradeSettingsChangedEvent",
                TradeSettingsChangedEvent(
                    trade=updated_trade,
                    timestamp=datetime.now(pytz.UTC),
                    changed_fields=[
                        "targets" if targets_changed else "",
                        "stop_loss" if stop_changed else "",
                    ],
                ),
            )
