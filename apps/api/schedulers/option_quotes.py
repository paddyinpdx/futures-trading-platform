"""
Option Quotes Scheduler

Fetches and stores option quotes during RTH.
Updates database and in-memory cache for UI consumption.
"""

import asyncio
from datetime import date, datetime

import pytz

from utils.logger import log_debug, log_error, log_info


async def option_quotes_scheduler(
    config: dict,
    get_trading_engine,
    get_schwab_client,
    get_db_pool,
    option_quotes_cache: dict,
    underlying_prices_cache: dict,
):
    """
    Fetch and store option quotes during RTH.
    Updates database and in-memory cache for UI consumption.
    Also updates SPX price in underlying_prices_cache.
    Frequency controlled by simulation.quote_update_interval config.

    Args:
        config: Trading configuration dict
        get_trading_engine: Function that returns trading engine
        get_schwab_client: Function that returns Schwab client
        get_db_pool: Function that returns database pool
        option_quotes_cache: In-memory cache for option quotes
        underlying_prices_cache: In-memory cache for underlying prices
    """
    # Get update interval from config (default 30 seconds)
    update_interval = config.get("simulation", {}).get("quote_update_interval", 30)
    log_info(f"Option quotes scheduler started (interval: {update_interval}s)")

    # Track market hours state to detect market close
    was_market_hours = False

    while True:
        await asyncio.sleep(update_interval)

        trading_engine = get_trading_engine()
        schwab_client = get_schwab_client()
        db_pool = get_db_pool()

        is_market_hours = trading_engine.is_market_hours() if trading_engine else False

        log_debug(
            f"Option quotes tick: engine={trading_engine is not None}, "
            f"schwab={schwab_client is not None}, "
            f"market_hours={is_market_hours}"
        )

        # Detect market close transition and cancel unfilled limit orders
        # Only cancel manually-created pending orders, NOT approval-required ones from restrictions
        if was_market_hours and not is_market_hours and db_pool:
            log_info("Market closed - cancelling unfilled limit orders")
            try:
                # Get pending orders that are NOT approval_required (manual limit orders only)
                pending = await db_pool.fetch(
                    """SELECT id, direction, limit_price FROM trades
                       WHERE status = 'pending' AND (approval_required IS NULL OR approval_required = FALSE)"""
                )
                for order in pending:
                    await db_pool.execute(
                        "UPDATE trades SET status = 'closed', exit_reason = 'cancelled', closed_at = NOW() WHERE id = $1",
                        order["id"],
                    )
                    log_info(
                        f"Cancelled pending {order['direction']} limit order at ${float(order['limit_price']):.2f}"
                    )
                if pending:
                    log_info(f"Cancelled {len(pending)} unfilled limit order(s) at market close")
            except Exception as e:
                log_error(f"Error cancelling pending orders at market close: {e}")

        was_market_hours = is_market_hours

        # Only during market hours
        if not trading_engine or not is_market_hours:
            option_quotes_cache["_status"]["last_error"] = "outside_rth"
            option_quotes_cache["_status"]["last_error_time"] = datetime.now(pytz.UTC)
            continue

        if not schwab_client:
            option_quotes_cache["_status"]["last_error"] = "schwab_unavailable"
            option_quotes_cache["_status"]["last_error_time"] = datetime.now(pytz.UTC)
            continue

        try:
            # Get current SPX price
            current_price = schwab_client.get_underlying_price("$SPX")
            if not current_price:
                log_debug("Option quotes scheduler: No SPX price available")
                option_quotes_cache["_status"]["last_error"] = "schwab_no_price"
                option_quotes_cache["_status"]["last_error_time"] = datetime.now(pytz.UTC)
                continue

            # Update SPX in underlying prices cache
            if "SPX" in underlying_prices_cache:
                underlying_prices_cache["SPX"]["price"] = current_price
                underlying_prices_cache["SPX"]["last_update"] = datetime.now(pytz.UTC)

                # Store in database
                try:
                    await db_pool.execute(
                        """
                        INSERT INTO underlying_prices (created_at, ticker, price, timeframe, source)
                        VALUES (NOW(), $1, $2, $3, $4)
                    """,
                        "SPX",
                        current_price,
                        None,
                        "Schwab",
                    )
                except Exception as db_err:
                    log_error(f"Failed to store SPX price: {db_err}")

                # Log price update
                log_info(f"Price update: SPX ${current_price:.2f} Schwab")

            log_debug(f"Option quotes scheduler: Fetching quotes for SPX @ ${current_price:.2f}")

            # Fetch quotes for both directions
            for direction in ["bullish", "bearish"]:
                contract_type = "CALL" if direction == "bullish" else "PUT"

                try:
                    # Get option chain
                    chain = schwab_client.get_option_chain(
                        symbol="$SPX",
                        contract_type=contract_type,
                        strike_count=5,  # ATM +/- 2
                        include_underlying_quote=True,
                    )

                    if not chain:
                        continue

                    # Extract strikes and quotes
                    map_key = "callExpDateMap" if direction == "bullish" else "putExpDateMap"
                    exp_map = chain.get(map_key, {})

                    if not exp_map:
                        continue

                    # Get today's expiration (DTE0)
                    today_key = None
                    for exp_date in exp_map.keys():
                        if date.today().strftime("%Y-%m-%d") in exp_date:
                            today_key = exp_date
                            break

                    if not today_key:
                        today_key = list(exp_map.keys())[0]

                    strikes_data = exp_map[today_key]

                    # Find ATM strike
                    strikes = sorted([float(s) for s in strikes_data.keys()])
                    atm_strike = min(strikes, key=lambda x: abs(x - current_price))
                    atm_index = strikes.index(atm_strike)

                    # Build result strikes
                    result_strikes = []
                    for offset in range(-2, 3):  # ATM-2 to ATM+2
                        idx = atm_index + offset
                        if 0 <= idx < len(strikes):
                            strike = strikes[idx]
                            strike_key = f"{strike:.1f}"

                            options = strikes_data.get(strike_key, [])
                            if options:
                                option = options[0]
                                quote_data = {
                                    "strike": strike,
                                    "offset": offset,
                                    "bid": option.get("bid", 0),
                                    "ask": option.get("ask", 0),
                                    "mark": option.get("mark", 0),
                                    "last": option.get("last", 0),
                                    "delta": option.get("delta"),
                                    "gamma": option.get("gamma"),
                                    "theta": option.get("theta"),
                                    "vega": option.get("vega"),
                                    "iv": option.get(
                                        "volatility"
                                    ),  # Schwab returns IV as "volatility"
                                    "symbol": option.get("symbol", ""),
                                }
                                result_strikes.append(quote_data)

                                # Store in database
                                try:
                                    await db_pool.execute(
                                        """
                                        INSERT INTO option_quotes (
                                            quote_time, symbol, option_type, strike, underlying_price,
                                            bid, ask, mid, last, delta, gamma, theta, vega, iv,
                                            ticker, source
                                        )
                                        VALUES (NOW(), $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15)
                                        ON CONFLICT (quote_time, symbol) DO UPDATE SET
                                            bid = EXCLUDED.bid,
                                            ask = EXCLUDED.ask,
                                            mid = EXCLUDED.mid,
                                            last = EXCLUDED.last,
                                            delta = EXCLUDED.delta,
                                            gamma = EXCLUDED.gamma,
                                            theta = EXCLUDED.theta,
                                            vega = EXCLUDED.vega,
                                            iv = EXCLUDED.iv
                                    """,
                                        quote_data["symbol"],
                                        "c" if direction == "bullish" else "p",
                                        strike,
                                        current_price,
                                        quote_data["bid"],
                                        quote_data["ask"],
                                        quote_data["mark"],
                                        quote_data["last"],
                                        quote_data["delta"],
                                        quote_data["gamma"],
                                        quote_data["theta"],
                                        quote_data["vega"],
                                        quote_data["iv"],
                                        "SPX",
                                        "schwab",
                                    )
                                except Exception as db_err:
                                    log_error(f"Failed to store option quote: {db_err}")

                    # Update cache
                    option_quotes_cache["SPX"][direction] = {
                        "strikes": result_strikes,
                        "underlying_price": current_price,
                        "atm_strike": atm_strike,
                        "last_update": datetime.now(pytz.UTC),
                    }

                except Exception as e:
                    log_error(f"Error fetching {direction} quotes: {e}")

            # Clear error status on success
            option_quotes_cache["_status"]["last_error"] = None
            option_quotes_cache["_status"]["last_success_time"] = datetime.now(pytz.UTC)

            log_debug(
                f"Option quotes updated: {len(option_quotes_cache['SPX']['bullish']['strikes'])} calls, "
                f"{len(option_quotes_cache['SPX']['bearish']['strikes'])} puts"
            )

        except Exception as e:
            log_error(f"Option quotes scheduler error: {e}")
            option_quotes_cache["_status"]["last_error"] = "schwab_error"
            option_quotes_cache["_status"]["last_error_time"] = datetime.now(pytz.UTC)
