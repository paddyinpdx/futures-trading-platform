"""
Positions Update Scheduler

Announces positions status every 15 minutes during market hours.
"""

import asyncio
from datetime import datetime
from decimal import Decimal

import pytz

from utils.logger import log_debug, log_error, log_warning
from utils.notify import notify


async def positions_update_scheduler(get_trading_engine, get_schwab_client, get_db_pool):
    """
    Announce positions status every 15 minutes during market hours.

    Args:
        get_trading_engine: Function that returns trading engine
        get_schwab_client: Function that returns Schwab client
        get_db_pool: Function that returns database pool
    """
    while True:
        await asyncio.sleep(60)  # Check every minute

        now = datetime.now(pytz.timezone("America/Los_Angeles"))

        # Skip on weekends
        if now.weekday() >= 5:  # Saturday = 5, Sunday = 6
            continue

        trading_engine = get_trading_engine()
        schwab_client = get_schwab_client()
        db_pool = get_db_pool()

        # Only during market hours
        if not trading_engine or not trading_engine.is_market_hours():
            continue

        # Every 15 minutes (on the quarter hour)
        if now.minute not in (0, 15, 30, 45):
            continue

        try:
            open_trades = await trading_engine.get_open_trades()

            # Get closed trades from today for daily totals
            today_start = datetime.now(pytz.timezone("America/Los_Angeles")).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            closed_trades = await db_pool.fetch(
                """
                SELECT option_pnl_pct, option_pnl_dollars
                FROM trades
                WHERE status = 'closed' AND closed_at >= $1
                """,
                today_start,
            )

            # Calculate daily totals
            total_trades_today = len(open_trades) + len(closed_trades)
            closed_pnl = sum(float(t["option_pnl_dollars"] or 0) for t in closed_trades)

            if not open_trades:
                # No open positions, but show daily totals if there were trades
                if total_trades_today > 0:
                    day_pnl_word = "profit" if closed_pnl >= 0 else "loss"
                    notify(
                        f"You have no positions open. "
                        f"Today: {total_trades_today} {'trade' if total_trades_today == 1 else 'trades'}, "
                        f"{abs(closed_pnl):.0f} dollars {day_pnl_word}"
                    )
                else:
                    notify("You have no positions open")
            else:
                # Get current price from Schwab API (replaces SPX1.pine price snapshots)
                current_price = 0
                if schwab_client:
                    try:
                        current_price = schwab_client.get_underlying_price("$SPX")
                        log_debug(f"Positions update: SPX price from Schwab = {current_price}")
                    except Exception as e:
                        log_warning(
                            f"Failed to get SPX price from Schwab for positions update: {e}"
                        )

                # Count calls vs puts
                calls = [t for t in open_trades if t["option_type"] == "call"]
                puts = [t for t in open_trades if t["option_type"] == "put"]

                # Count breakevens
                be_count = sum(1 for t in open_trades if t.get("breakeven_triggered"))

                # Calculate open P&L
                open_pnl = 0
                for trade in open_trades:
                    entry = float(trade["entry_option_price"])
                    quote = await trading_engine._get_option_quote(
                        Decimal(str(current_price)),
                        trade["strike"],
                        trade["option_type"],
                        trading_engine._current_time(),
                        option_symbol=trade.get("option_symbol"),
                        schwab_client=schwab_client,
                    )
                    pnl_dollars = (float(quote.price) - entry) * 100
                    open_pnl += pnl_dollars

                # Calculate total day P&L
                total_day_pnl = open_pnl + closed_pnl

                # Build message
                count = len(open_trades)
                if calls and puts:
                    position_text = f"{len(calls)} calls and {len(puts)} puts"
                elif calls:
                    position_text = f"{count} {'call' if count == 1 else 'calls'}"
                else:
                    position_text = f"{count} {'put' if count == 1 else 'puts'}"

                be_text = ""
                if be_count > 0:
                    be_text = f", {be_count} moved to break even"

                open_pnl_word = "profit" if open_pnl >= 0 else "loss"
                day_pnl_word = "profit" if total_day_pnl >= 0 else "loss"

                notify(
                    f"You have {position_text} open{be_text}. "
                    f"Current {open_pnl_word}: {abs(open_pnl):.0f} dollars. "
                    f"Today: {total_trades_today} {'trade' if total_trades_today == 1 else 'trades'}, "
                    f"{abs(total_day_pnl):.0f} dollars {day_pnl_word}"
                )

            await asyncio.sleep(60)  # Don't trigger again this minute

        except Exception as e:
            log_error(f"Positions update error: {e}")
