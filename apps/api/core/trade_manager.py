"""
Trade Manager for Keryx

Manages simulated 0DTE option trades based on indicator signals.
Handles trade entry, exit logic, P&L tracking, and daily reporting.

Now supports live Schwab data via options_service with simulator fallback.
"""

import asyncio
import logging
from datetime import datetime, date, time, timedelta
from decimal import Decimal
from typing import Optional
from uuid import UUID
import pytz

import asyncpg
from options.types import OptionQuote
from utils.logger import log_info, log_debug, log_error, log_warning
from core.signal_qualifier import SignalQualifier, get_latest_levels_async, get_active_fvg_zones, get_latest_market_conditions, map_ticker_for_levels
from core.pnl_calculator import calculate_pnl, calculate_pnl_pct
from core.exit_checker import check_exit_conditions


class TradeManager:
    """
    Manages simulated options trades.

    Flow:
    1. Signal arrives with confidence score
    2. If confidence >= threshold, open simulated trade
    3. Monitor price updates, check stop/target based on management mode
    4. Close trade when target/stop hit or at EOD
    5. Generate daily report

    Uses live Schwab data when available, falls back to simulator.
    """

    def __init__(self, db_pool: asyncpg.Pool, config: dict, schwab_clients: dict = None):
        """
        Initialize trade manager with multi-account support.

        Args:
            db_pool: asyncpg connection pool
            config: Trading configuration dict
            schwab_clients: Dict of account_name -> SchwabClient instances
        """
        self.db = db_pool
        self.config = config
        self.tz = pytz.timezone(config.get("timezone", "America/Los_Angeles"))

        # Multi-account configuration
        from config_loader import TradingConfig
        self.trading_config = TradingConfig(config)

        # Schwab clients for live data and orders (one per account)
        self.schwab_clients = schwab_clients or {}
        self.live_trading = config.get("live_trading", False)

        # Parse times
        self.market_open = self._parse_time(config.get("market_open", "06:30"))
        self.market_close = self._parse_time(config.get("market_close", "13:00"))
        self.last_entry_time = self._parse_time(config.get("last_entry_time", "12:30"))

        # Management modes
        self.default_mode = config.get("default_mode", "runner")
        self.modes = config.get("modes", {})

        # Initialize signal qualifier (always enabled)
        qualifier_config = config.get("signal_qualification", {})
        self.qualifier = SignalQualifier(qualifier_config, self.tz)

        data_source = "LIVE" if self.schwab_clients else "SIM"
        trading_mode = "REAL ORDERS" if self.live_trading else "SIMULATED"
        account_count = len(self.schwab_clients)
        log_info(f"TradeManager initialized: {data_source} pricing, {trading_mode}, "
                 f"accounts={account_count}, active={self.trading_config.active_account_name}, "
                 f"default_mode={self.default_mode}, signal_qualifier=ON")

    def _parse_time(self, time_str: str) -> time:
        """Parse HH:MM string to time object."""
        parts = time_str.split(":")
        return time(int(parts[0]), int(parts[1]))

    def _now(self) -> datetime:
        """Get current time in configured timezone."""
        # Check for mock RTH time (for testing outside RTH hours)
        mock_time_value = self.config.get("mock_rth_start_time")
        if mock_time_value:
            # Parse HHMM format (e.g., 1930 = 19:30, 630 = 06:30)
            mock_time_str = str(mock_time_value).zfill(4)  # Pad to 4 digits: 630 -> 0630
            mock_hour = int(mock_time_str[:2])
            mock_minute = int(mock_time_str[2:])
            mock_time_obj = time(mock_hour, mock_minute)

            # Use today's date with the mocked time
            base_date = datetime.now(self.tz).date()
            mock_dt = datetime.combine(base_date, mock_time_obj)
            mock_dt = self.tz.localize(mock_dt)

            # Adjust to Monday if today is weekend
            weekday = mock_dt.weekday()
            if weekday >= 5:  # Saturday or Sunday
                days_until_monday = (7 - weekday) % 7
                mock_dt = mock_dt + timedelta(days=days_until_monday)
            return mock_dt
        return datetime.now(self.tz)

    def _current_time(self) -> time:
        """Get current time (just time component)."""
        return self._now().time()

    def is_trading_enabled(self) -> bool:
        """Check if trading is enabled."""
        return self.config.get("enabled", False)

    def is_market_hours(self, check_time: time = None) -> bool:
        """Check if within market hours.

        Args:
            check_time: Optional time to check. If None, uses current time.
        """
        current = check_time if check_time else self._current_time()
        return self.market_open <= current < self.market_close

    def is_past_last_entry(self) -> bool:
        """Check if past last entry time (no new trades)."""
        return self._current_time() >= self.last_entry_time

    def get_mode_config(self, mode_name: str = None) -> dict:
        """Get configuration for a management mode."""
        mode = mode_name or self.default_mode
        return self.modes.get(mode, {})

    def get_available_modes(self) -> list:
        """Get list of available management modes."""
        return list(self.modes.keys())

    # =========================================================================
    # Option Quote Helpers (Live, Historical, or Simulated)
    # =========================================================================

    async def _get_historical_quote(
        self,
        underlying: Decimal,
        strike: Decimal,
        option_type: str,
        timestamp: datetime
    ) -> OptionQuote:
        """
        Get historical option quote from option_quotes table.

        Args:
            underlying: Current SPX price
            strike: Option strike
            option_type: "call" or "put"
            timestamp: Timestamp to query (from replay)

        Returns:
            OptionQuote from historical data

        Raises:
            ValueError: If no historical data found
        """
        # Query option_quotes table for closest match
        # Use a small time window (±1 minute) and strike tolerance
        time_window = timedelta(minutes=1)
        strike_tolerance = Decimal("2.5")  # Allow ±2.5 strike difference

        quote_data = await self.db.fetchrow("""
            SELECT
                strike, option_type, bid, ask, mid, last,
                delta, gamma, theta, vega, iv, timestamp
            FROM option_quotes
            WHERE timestamp >= $1
            AND timestamp <= $2
            AND strike >= $3
            AND strike <= $4
            AND option_type = $5
            ORDER BY
                ABS(EXTRACT(EPOCH FROM (timestamp - $6))) ASC,
                ABS(strike - $7) ASC
            LIMIT 1
        """,
            timestamp - time_window,
            timestamp + time_window,
            strike - strike_tolerance,
            strike + strike_tolerance,
            option_type.upper(),
            timestamp,
            strike
        )

        if not quote_data:
            # No historical data found - return graceful fallback with intrinsic value
            log_warning(
                f"No historical option data found for {option_type.upper()} {strike} "
                f"at {timestamp.isoformat()}. Using intrinsic value fallback."
            )

            # Calculate intrinsic value as fallback
            intrinsic = self._calc_intrinsic(underlying, strike, option_type)
            # Use intrinsic as price (no extrinsic when data is missing)
            price = max(intrinsic, Decimal("0.01"))  # Minimum $0.01

            return OptionQuote(
                option_type=option_type,
                strike=strike,
                underlying_price=underlying,
                price=price,
                intrinsic=intrinsic,
                extrinsic=Decimal("0"),
                delta=Decimal("0"),
                gamma=None,
                iv=None,
                minutes_to_expiry=0
            )

        # Use mid price if available, otherwise average bid/ask
        price = quote_data["mid"]
        if price is None:
            if quote_data["bid"] and quote_data["ask"]:
                price = (Decimal(str(quote_data["bid"])) + Decimal(str(quote_data["ask"]))) / 2
            elif quote_data["last"]:
                price = Decimal(str(quote_data["last"]))
            else:
                # No valid price - use intrinsic as fallback
                log_warning(
                    f"No valid price data (mid/bid/ask/last) for {option_type.upper()} "
                    f"{strike} at {timestamp.isoformat()}. Using intrinsic value."
                )
                intrinsic = self._calc_intrinsic(underlying, strike, option_type)
                price = max(intrinsic, Decimal("0.01"))

                return OptionQuote(
                    option_type=option_type,
                    strike=strike,
                    underlying_price=underlying,
                    price=price,
                    intrinsic=intrinsic,
                    extrinsic=Decimal("0"),
                    delta=Decimal("0"),
                    gamma=None,
                    iv=None,
                    minutes_to_expiry=0
                )

        price = Decimal(str(price))
        intrinsic = self._calc_intrinsic(underlying, strike, option_type)
        extrinsic = price - intrinsic

        log_debug(f"Using HISTORICAL quote: {strike} {option_type} @ ${price:.2f} "
                 f"(from {quote_data['timestamp'].isoformat()})")

        return OptionQuote(
            option_type=option_type,
            strike=Decimal(str(quote_data["strike"])),
            underlying_price=underlying,
            price=price,
            intrinsic=intrinsic,
            extrinsic=extrinsic,
            delta=Decimal(str(quote_data["delta"])) if quote_data["delta"] else Decimal("0"),
            gamma=Decimal(str(quote_data["gamma"])) if quote_data["gamma"] else None,
            iv=Decimal(str(quote_data["iv"])) if quote_data["iv"] else None,
            minutes_to_expiry=0  # Not used for historical data
        )

    async def _get_option_quote(
        self,
        underlying: Decimal,
        strike: Decimal,
        option_type: str,
        current_time: time,
        option_symbol: str = None,
        schwab_client=None,
        simulation_timestamp: datetime = None
    ) -> OptionQuote:
        """
        Get option quote from Schwab API or historical data.

        Args:
            underlying: Current SPX price
            strike: Option strike
            option_type: "call" or "put"
            current_time: Current time for expiry calculation
            option_symbol: Schwab option symbol (if available)
            schwab_client: Schwab client to use for live quotes
            simulation_timestamp: Timestamp for historical simulation (if in simulation mode)

        Returns:
            OptionQuote from live API or historical data

        Raises:
            ValueError: If no data available (no simulator fallback)
        """
        # Mode 1: Simulation with historical ThetaData
        if simulation_timestamp:
            return await self._get_historical_quote(underlying, strike, option_type, simulation_timestamp)

        # Mode 2: Live trading with Schwab API
        if schwab_client and option_symbol:
            try:
                quote = schwab_client.get_option_quote(option_symbol)

                if quote and quote.mid:
                    log_debug(f"Using LIVE quote: {strike} {option_type} @ ${quote.mid:.2f}")

                    intrinsic = self._calc_intrinsic(underlying, strike, option_type)
                    extrinsic = Decimal(str(quote.mid)) - intrinsic

                    return OptionQuote(
                        option_type=option_type,
                        strike=strike,
                        underlying_price=underlying,
                        price=Decimal(str(quote.mid)),
                        intrinsic=intrinsic,
                        extrinsic=extrinsic,
                        delta=Decimal(str(quote.delta)) if quote.delta else Decimal("0"),
                        gamma=Decimal(str(quote.gamma)) if quote.gamma else None,
                        iv=Decimal(str(quote.iv)) if quote.iv else None,
                        minutes_to_expiry=0  # Not used for live quotes
                    )
            except Exception as e:
                log_error(f"Live quote failed: {e}")
                raise ValueError(f"Failed to get live quote for {option_type.upper()} {strike}: {e}")

        # No fallback - error if no data source available
        raise ValueError(
            f"No price data available for {option_type.upper()} {strike}. "
            f"Provide either simulation_timestamp (for historical) or schwab_client + option_symbol (for live)."
        )

    async def _get_atm_quote(
        self,
        underlying: Decimal,
        direction: str,
        current_time: time,
        schwab_client=None,
        simulation_timestamp: datetime = None
    ) -> tuple:
        """
        Get ATM quote from Schwab API or historical data.

        Args:
            underlying: Current underlying price
            direction: 'bullish' (call) or 'bearish' (put)
            current_time: Current time
            schwab_client: Schwab client for live quotes
            simulation_timestamp: Timestamp for historical data

        Returns:
            (OptionQuote, option_symbol) tuple

        Raises:
            ValueError: If no data available
        """
        option_type = "call" if direction == "bullish" else "put"
        option_symbol = None

        # Mode 1: Historical simulation - query ATM from option_quotes
        if simulation_timestamp:
            # Find strike closest to underlying with delta near 0.50
            time_window = timedelta(minutes=1)

            quote_data = await self.db.fetchrow("""
                SELECT
                    strike, option_type, bid, ask, mid, last,
                    delta, gamma, theta, vega, iv, timestamp
                FROM option_quotes
                WHERE timestamp >= $1
                AND timestamp <= $2
                AND option_type = $3
                AND ABS(delta - 0.5) < 0.15
                ORDER BY
                    ABS(EXTRACT(EPOCH FROM (timestamp - $4))) ASC,
                    ABS(delta - 0.5) ASC,
                    ABS(strike - $5) ASC
                LIMIT 1
            """,
                simulation_timestamp - time_window,
                simulation_timestamp + time_window,
                option_type.upper(),
                simulation_timestamp,
                underlying
            )

            if not quote_data:
                raise ValueError(
                    f"No historical ATM {option_type.upper()} found near ${underlying} "
                    f"at {simulation_timestamp.isoformat()}"
                )

            # Use mid price if available, otherwise average bid/ask
            price = quote_data["mid"]
            if price is None:
                if quote_data["bid"] and quote_data["ask"]:
                    price = (Decimal(str(quote_data["bid"])) + Decimal(str(quote_data["ask"]))) / 2
                elif quote_data["last"]:
                    price = Decimal(str(quote_data["last"]))
                else:
                    raise ValueError(f"No valid price data for ATM {option_type.upper()}")

            price = Decimal(str(price))
            strike = Decimal(str(quote_data["strike"]))
            intrinsic = self._calc_intrinsic(underlying, strike, option_type)
            extrinsic = price - intrinsic

            log_debug(f"Using HISTORICAL ATM quote: {strike} {option_type} @ ${price:.2f}")

            opt_quote = OptionQuote(
                option_type=option_type,
                strike=strike,
                underlying_price=underlying,
                price=price,
                intrinsic=intrinsic,
                extrinsic=extrinsic,
                delta=Decimal(str(quote_data["delta"])) if quote_data["delta"] else Decimal("0.50"),
                gamma=Decimal(str(quote_data["gamma"])) if quote_data["gamma"] else Decimal("0"),
                iv=Decimal(str(quote_data["iv"])) if quote_data["iv"] else Decimal("0"),
                minutes_to_expiry=0
            )

            return opt_quote, None

        # Mode 2: Live trading with Schwab API
        if schwab_client:
            try:
                # Get option by delta (0.50 for ATM)
                symbol, quote = schwab_client.get_option_by_delta(
                    direction=direction,
                    target_delta=0.50,
                    underlying_price=float(underlying)
                )

                if symbol and quote and quote.mid:
                    log_debug(f"Using LIVE ATM quote: {quote.strike} {direction} @ ${quote.mid:.2f}")

                    strike = Decimal(str(quote.strike))
                    intrinsic = self._calc_intrinsic(underlying, strike, quote.option_type.lower())
                    extrinsic = Decimal(str(quote.mid)) - intrinsic

                    opt_quote = OptionQuote(
                        option_type=quote.option_type.lower(),
                        strike=strike,
                        underlying_price=underlying,
                        price=Decimal(str(quote.mid)),
                        intrinsic=intrinsic,
                        extrinsic=extrinsic,
                        delta=Decimal(str(quote.delta)) if quote.delta else Decimal("0.50"),
                        gamma=Decimal(str(quote.gamma)) if quote.gamma else Decimal("0"),
                        iv=Decimal(str(quote.iv)) if quote.iv else Decimal("0"),
                        minutes_to_expiry=0
                    )

                    return opt_quote, symbol

            except Exception as e:
                log_error(f"Live ATM quote failed: {e}")
                raise ValueError(f"Failed to get live ATM {direction} quote: {e}")

        # No fallback - error if no data source
        raise ValueError(
            f"No ATM quote available for {direction}. "
            f"Provide either simulation_timestamp or schwab_client."
        )

    def _calc_intrinsic(self, underlying, strike, option_type) -> Decimal:
        """Calculate intrinsic value."""
        underlying = Decimal(str(underlying))
        strike = Decimal(str(strike))
        if option_type == "call":
            return max(Decimal("0"), underlying - strike)
        else:
            return max(Decimal("0"), strike - underlying)

    def is_using_live_data(self) -> bool:
        """Check if currently using live data."""
        return len(self.schwab_clients) > 0

    # =========================================================================
    # Database Operations
    # =========================================================================

    async def store_trade_alert(self, alert: dict) -> UUID:
        """
        Store trade alert (actionable signal) with deduplication.

        Args:
            alert: dict with ticker, source, direction, confidence, price, message, icons, timestamp

        Returns:
            UUID of trade_alert record
        """
        ticker = alert.get("ticker")
        message = alert.get("message", "")
        price = Decimal(str(alert["price"])) if alert.get("price") else None
        confidence = alert.get("confidence", 0)

        # Parse custom timestamp if provided (ISO format string)
        custom_timestamp = None
        if alert.get("timestamp"):
            from dateutil import parser as dt_parser
            try:
                custom_timestamp = dt_parser.parse(alert["timestamp"])
                if custom_timestamp.tzinfo is None:
                    custom_timestamp = self.tz.localize(custom_timestamp)
            except Exception as e:
                log_debug(f"Failed to parse custom timestamp: {e}")

        # Check for recent duplicate (within last 60 seconds)
        existing = await self.db.fetchrow("""
            SELECT id
            FROM trade_alerts
            WHERE ticker = $1
            AND price = $2
            AND confidence = $3
            AND created_at > NOW() - INTERVAL '60 seconds'
            ORDER BY created_at DESC
            LIMIT 1
        """, ticker, price, confidence)

        if existing:
            log_debug(f"Duplicate trade alert detected, using existing ID: {existing['id']}")
            return existing["id"]

        # No recent duplicate found, insert new trade alert
        if custom_timestamp:
            row = await self.db.fetchrow("""
                INSERT INTO trade_alerts (created_at, ticker, source, direction, confidence, price, message, icons)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                RETURNING id
            """,
                custom_timestamp,
                ticker,
                alert.get("source", "REV"),
                alert.get("direction"),
                confidence,
                price,
                message,
                alert.get("icons")
            )
        else:
            row = await self.db.fetchrow("""
                INSERT INTO trade_alerts (ticker, source, direction, confidence, price, message, icons)
                VALUES ($1, $2, $3, $4, $5, $6, $7)
                RETURNING id
            """,
                ticker,
                alert.get("source", "REV"),
                alert.get("direction"),
                confidence,
                price,
                message,
                alert.get("icons")
            )
        return row["id"]

    async def store_level_alert(
        self,
        ticker: str,
        source: str,
        level_name: str,
        level_price: float,
        current_price: float,
        distance: float,
        proximity_type: str,
        message: str,
        icons: str = None
    ) -> UUID:
        """
        Store level proximity alert.

        Args:
            ticker: Ticker symbol (SPX, MES1, etc.)
            source: Source indicator (levels.pine, price.pine, etc.)
            level_name: Level name (vwap, poc, settlement, etc.)
            level_price: Price of the level
            current_price: Current market price
            distance: Distance from level in points
            proximity_type: Type of proximity (near, cross, above, below)
            message: Alert message for TTS
            icons: Display icons

        Returns:
            UUID of level_alert record
        """
        row = await self.db.fetchrow("""
            INSERT INTO level_alerts (
                ticker, source, level_name, level_price, current_price,
                distance, proximity_type, message, icons
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
            RETURNING id
        """,
            ticker,
            source,
            level_name,
            Decimal(str(level_price)),
            Decimal(str(current_price)),
            Decimal(str(distance)),
            proximity_type,
            message,
            icons
        )
        return row["id"]

    async def store_alert(self, alert: dict) -> UUID:
        """
        DEPRECATED: Legacy method for backward compatibility.
        Use store_trade_alert() or store_level_alert() instead.

        Store raw alert in database with deduplication.
        """
        ticker = alert.get("ticker")
        message = alert.get("message", "")
        price = Decimal(str(alert["price"])) if alert.get("price") else None

        # Check for recent duplicate (within last 60 seconds)
        existing = await self.db.fetchrow("""
            SELECT id
            FROM alerts
            WHERE ticker = $1
            AND message = $2
            AND price = $3
            AND timestamp > NOW() - INTERVAL '60 seconds'
            ORDER BY timestamp DESC
            LIMIT 1
        """, ticker, message, price)

        if existing:
            log_debug(f"Duplicate alert detected, using existing ID: {existing['id']}")
            return existing["id"]

        # No recent duplicate found, insert new alert
        row = await self.db.fetchrow("""
            INSERT INTO alerts (ticker, source, message, direction, price, alert_type, raw_message)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            RETURNING id
        """,
            ticker,
            alert.get("source"),
            message,
            alert.get("direction"),
            price,
            alert.get("alert_type", "signal"),
            message  # Store original message as raw_message
        )
        return row["id"]

    async def store_confidence(
        self,
        alert_id: UUID,
        raw_score: int,
        qualification_result
    ) -> UUID:
        """
        Store confidence record with raw and qualified scores.

        Args:
            alert_id: Alert UUID
            raw_score: Original confidence from indicator
            qualification_result: SignalQualificationResult object

        Returns:
            UUID of created confidence record
        """
        import json

        qualified_score = qualification_result.confidence

        # Build qualification_details JSONB
        details = {
            "action": qualification_result.action,
            "skip_reason": qualification_result.skip_reason,
            "tags": qualification_result.tags,
            "stop_loss_pct": float(qualification_result.stop_loss_pct) if qualification_result.stop_loss_pct else None,
            "profit_target_pct": float(qualification_result.profit_target_pct) if qualification_result.profit_target_pct else None,
            "nearest_support": qualification_result.nearest_support,
            "nearest_resistance": qualification_result.nearest_resistance,
            "confluence_count": qualification_result.confluence_count,
            "directional_bias": qualification_result.directional_bias
        }

        # Extract flowchart trace if available
        flowchart_trace = qualification_result.flowchart_trace

        row = await self.db.fetchrow("""
            INSERT INTO confidences (alert_id, raw_score, qualified_score, qualification_details, qualification_trace)
            VALUES ($1, $2, $3, $4, $5)
            RETURNING id
        """, alert_id, raw_score, qualified_score, json.dumps(details), json.dumps(flowchart_trace) if flowchart_trace else None)

        return row["id"]

    async def store_level(self, ticker: str, name: str, price: float, source: str = None, display_name: str = None, raw_message: str = None):
        """Store a level snapshot only if value changed."""
        last = await self.db.fetchrow("""
            SELECT price FROM levels
            WHERE ticker = $1 AND name = $2
            ORDER BY timestamp DESC LIMIT 1
        """, ticker, name)

        if last and float(last["price"]) == price:
            return

        await self.db.execute("""
            INSERT INTO levels (ticker, name, price, source, display_name, raw_message)
            VALUES ($1, $2, $3, $4, $5, $6)
        """, ticker, name, Decimal(str(price)), source, display_name, raw_message)


    async def store_zone(self, ticker: str, zone_type: str, top: float, bottom: float, source: str = None, raw_message: str = None):
        """Store a new FVG zone if it doesn't already exist."""
        if "bull" in zone_type:
            zone_name = "demand"
        elif "bear" in zone_type:
            zone_name = "supply"
        else:
            zone_name = zone_type

        existing = await self.db.fetchrow("""
            SELECT id FROM zones
            WHERE ticker = $1 AND name = $2
              AND ABS(top_price - $3) < 0.25
              AND ABS(bottom_price - $4) < 0.25
              AND invalidated_at IS NULL
        """, ticker, zone_name, top, bottom)

        if existing:
            return

        await self.db.execute("""
            INSERT INTO zones (ticker, name, top_price, bottom_price, raw_message)
            VALUES ($1, $2, $3, $4, $5)
        """, ticker, zone_name, Decimal(str(top)), Decimal(str(bottom)), raw_message)

    async def check_zone_fills(self, ticker: str, price: float):
        """Check if price has tapped any open zones and mark them filled."""
        filled_zones = await self.db.fetch("""
            UPDATE zones
            SET invalidated_at = NOW()
            WHERE ticker = $1
              AND invalidated_at IS NULL
              AND $2 BETWEEN bottom_price AND top_price
            RETURNING *
        """, ticker, Decimal(str(price)))

        return [dict(z) for z in filled_zones]

    async def store_gap(self, ticker: str, distance: float, direction: str, fill_price: float, raw_message: str = None):
        """Store gap information, clearing any previous unfilled gaps for this ticker."""
        # Mark any existing unfilled gaps as filled (new RTH day started)
        await self.db.execute("""
            UPDATE gaps
            SET filled_at = NOW()
            WHERE ticker = $1 AND filled_at IS NULL
        """, ticker)

        # Insert new gap
        await self.db.execute("""
            INSERT INTO gaps (ticker, distance, direction, fill_price, raw_message)
            VALUES ($1, $2, $3, $4, $5)
        """, ticker, Decimal(str(distance)), direction, Decimal(str(fill_price)), raw_message)

        log_info(f"Gap detected: {ticker} gap {direction} {distance:.2f} pts, fill @ {fill_price:.2f}")

    async def check_gap_fill(self, ticker: str, price: float):
        """Check if price has filled any open gaps and mark them filled."""
        filled_gaps = await self.db.fetch("""
            UPDATE gaps
            SET filled_at = NOW()
            WHERE ticker = $1
              AND filled_at IS NULL
              AND (
                (direction = 'up' AND $2 <= fill_price) OR
                (direction = 'down' AND $2 >= fill_price)
              )
            RETURNING *
        """, ticker, Decimal(str(price)))

        for gap in filled_gaps:
            log_info(f"Gap filled: {ticker} {gap['direction']} gap of {gap['distance']:.2f} pts filled @ {price:.2f}")

        return [dict(g) for g in filled_gaps]

    async def get_open_trades(self, ticker: str = None, include_live: bool = True) -> list:
        """
        Get open trades.

        Args:
            ticker: Optional ticker filter
            include_live: If True (default), returns all open trades.
                          If False, excludes live trades (for price-based monitoring).

        For live trade order status monitoring, use check_live_trades().
        """
        query = """
            SELECT
                t.*,
                c.raw_score,
                c.qualified_score,
                c.qualification_details
            FROM trades t
            LEFT JOIN confidences c ON t.confidence_id = c.id
            WHERE t.status = 'open'
        """
        if not include_live:
            query += " AND (t.is_live = FALSE OR t.is_live IS NULL)"
        if ticker:
            query += f" AND t.ticker = ${2 if not include_live else 1}"
            return await self.db.fetch(query, ticker)
        return await self.db.fetch(query)

    async def update_trade_mode(self, trade_id: UUID, mode: str) -> bool:
        """Update management mode for a trade."""
        if mode not in self.modes:
            return False
        await self.db.execute(
            "UPDATE trades SET management_mode = $1 WHERE id = $2",
            mode, trade_id
        )
        return True

    # =========================================================================
    # Trade Management
    # =========================================================================

    def _check_spx_price_exit(
        self,
        trade: dict,
        current_spx_price: float,
        pnl_pct: float,
        peak_pnl_pct: float,
        minutes_to_close: float,
        mode_config: dict
    ) -> dict:
        """
        Check exit using SPX price levels (direction-aware).

        Call (bullish): profit when SPX >= target, stop when SPX <= stop
        Put (bearish): profit when SPX <= target, stop when SPX >= stop

        Returns:
            dict with keys: should_exit, exit_reason, breakeven_just_triggered, effective_stop
        """
        from exit_checker import ExitCheckResult

        option_type = trade["option_type"]
        spx_profit_target = float(trade["spx_profit_target"]) if trade.get("spx_profit_target") else None
        spx_stop_loss = float(trade["spx_stop_loss"]) if trade.get("spx_stop_loss") else None
        breakeven_triggered = trade.get("breakeven_triggered", False)
        breakeven_mode = trade.get("breakeven_mode", "option_pct")
        spx_breakeven_price = float(trade["spx_breakeven_price"]) if trade.get("spx_breakeven_price") else None

        log_debug(f"SPX exit check: {option_type.upper()} @ SPX {current_spx_price:.2f}, stop={spx_stop_loss}, target={spx_profit_target}, BE={breakeven_triggered}")

        # Check breakeven trigger (can be % or SPX price)
        breakeven_just_triggered = False
        if not breakeven_triggered:
            be_config = mode_config.get("breakeven", {})
            if be_config.get("enabled"):
                if breakeven_mode == "spx_price" and spx_breakeven_price:
                    # SPX price-based breakeven
                    if option_type == "call":
                        breakeven_just_triggered = current_spx_price >= spx_breakeven_price
                    else:
                        breakeven_just_triggered = current_spx_price <= spx_breakeven_price
                else:
                    # % based breakeven (default)
                    trigger_pct = be_config.get("trigger_pct", 25)
                    breakeven_just_triggered = pnl_pct >= trigger_pct

        # Effective stop (considering breakeven)
        if breakeven_triggered and breakeven_mode == "spx_price" and spx_breakeven_price:
            effective_stop = spx_breakeven_price
        else:
            effective_stop = spx_stop_loss

        # Direction-specific exit checks
        exit_reason = None

        if option_type == "call":
            # CALL: profit on SPX rise, stop on SPX fall
            if spx_profit_target and current_spx_price >= spx_profit_target:
                exit_reason = "spx_target"
                log_info(f"🎯 SPX target hit: CALL target {spx_profit_target} reached at SPX {current_spx_price:.2f}")
            elif effective_stop and current_spx_price <= effective_stop:
                exit_reason = "spx_breakeven" if breakeven_triggered else "spx_stop"
                log_info(f"🛑 SPX stop hit: CALL stop {effective_stop} triggered at SPX {current_spx_price:.2f}")
        else:
            # PUT: profit on SPX fall, stop on SPX rise
            if spx_profit_target and current_spx_price <= spx_profit_target:
                exit_reason = "spx_target"
                log_info(f"🎯 SPX target hit: PUT target {spx_profit_target} reached at SPX {current_spx_price:.2f}")
            elif effective_stop and current_spx_price >= effective_stop:
                exit_reason = "spx_breakeven" if breakeven_triggered else "spx_stop"
                log_info(f"🛑 SPX stop hit: PUT stop {effective_stop} triggered at SPX {current_spx_price:.2f}")

        # Check option % based breakeven stop (when breakeven_mode is "option_pct")
        if exit_reason is None and breakeven_triggered and breakeven_mode == "option_pct":
            be_config = mode_config.get("breakeven", {})
            lock_pct = be_config.get("lock_pct", 2.0)
            # Exit when P&L drops to lock_pct (e.g., lock in +2% profit)
            if pnl_pct <= lock_pct:
                exit_reason = "breakeven"

        # Trailing stops still use option % (protect against decay)
        if exit_reason is None:
            trailing_config = mode_config.get("trailing", {})
            if trailing_config.get("enabled"):
                trigger_pct = trailing_config.get("trigger_pct", 30)
                trail_pct = trailing_config.get("trail_pct", 15)

                if peak_pnl_pct >= trigger_pct:
                    trailing_stop = peak_pnl_pct - trail_pct
                    if pnl_pct <= trailing_stop:
                        exit_reason = "trailing_stop"

        return ExitCheckResult(
            should_exit=exit_reason is not None,
            exit_reason=exit_reason,
            breakeven_just_triggered=breakeven_just_triggered,
            effective_stop=float(effective_stop) if effective_stop else 0,
            trailing_stop=None  # Not implemented for SPX price mode yet
        )

    async def process_signal(self, alert: dict, simulation_timestamp: datetime = None, require_approval: bool = False) -> dict:
        """
        Process incoming signal and potentially open trade.

        Args:
            alert: Alert data dictionary
            simulation_timestamp: Timestamp for historical simulation (if in simulation mode)
            require_approval: If True, create pending order instead of opening immediately
        """
        alert_id = await self.store_trade_alert(alert)

        if not self.is_trading_enabled():
            return {"action": "disabled", "alert_id": str(alert_id)}

        # Determine the time to use for market hours check
        # Use custom timestamp from alert if present (for manual/historical alerts)
        check_time = None
        if alert.get("timestamp"):
            from dateutil import parser as dt_parser
            try:
                ts = dt_parser.parse(alert["timestamp"])
                if ts.tzinfo is None:
                    ts = self.tz.localize(ts)
                check_time = ts.astimezone(self.tz).time()
            except Exception:
                pass  # Fall back to current time
        elif simulation_timestamp:
            check_time = simulation_timestamp.time()

        if not self.is_market_hours(check_time):
            return {"action": "skip", "reason": "outside market hours", "alert_id": str(alert_id)}

        ticker = alert.get("ticker", "")
        allowed = self.config.get("allowed_tickers", [])
        if allowed and ticker not in allowed:
            return {
                "action": "skip",
                "reason": f"ticker {ticker} not in allowed list",
                "alert_id": str(alert_id)
            }

        # Check if past last entry time - will require user confirmation
        requires_confirmation = self.is_past_last_entry()

        # Process confidence for signals with confidence > 0
        raw_confidence = alert.get("confidence", 0) or 0
        confidence_id = None
        qualified_confidence = raw_confidence
        qualification_tags = []

        if raw_confidence > 0:
            # Import get_cached_price here to avoid circular dependency
            from main import get_cached_price

            # Get levels, zones, and market conditions for signal qualification
            ticker = alert.get("ticker", "SPX")
            levels = await get_latest_levels_async(self.db, ticker)
            fvg_zones = await get_active_fvg_zones(self.db, ticker)
            market_conditions = await get_latest_market_conditions(self.db, ticker)
            current_price = float(alert.get("price", 0))

            # Determine which ticker the levels are based on
            level_ticker = map_ticker_for_levels(ticker)

            # Process through signal qualifier
            qualification_result = self.qualifier.process(
                signal={
                    "direction": alert.get("direction"),
                    "confidence": raw_confidence,
                    "price": current_price
                },
                levels=levels,
                current_price=current_price,
                fvg_zones=fvg_zones,
                market_conditions=market_conditions,
                level_ticker=level_ticker,
                get_price_func=get_cached_price
            )

            # Store confidence record
            confidence_id = await self.store_confidence(alert_id, raw_confidence, qualification_result)

            # Update trade_alert with confidence_id
            await self.db.execute(
                "UPDATE trade_alerts SET confidence_id = $1 WHERE id = $2",
                confidence_id, alert_id
            )

            # Check if qualifier says skip
            if qualification_result.action == "skip":
                log_debug(f"Signal skipped: {raw_confidence} → {qualification_result.confidence}, reason: {qualification_result.skip_reason}")
                return {
                    "action": "skip",
                    "reason": qualification_result.skip_reason,
                    "alert_id": str(alert_id),
                    "confidence_id": str(confidence_id),
                    "qualification": qualification_result.to_dict()
                }

            qualified_confidence = qualification_result.confidence
            qualification_tags = qualification_result.tags
            log_info(f"Signal qualification: {raw_confidence} → {qualified_confidence}, tags: {qualification_tags}")

            # Check minimum confidence threshold
            min_confidence = self.config.get("signal_qualification", {}).get("min_confidence", 0)
            if qualified_confidence < min_confidence:
                log_debug(f"Signal below minimum confidence: {qualified_confidence} < {min_confidence}")
                return {
                    "action": "skip",
                    "reason": f"qualified_confidence ({qualified_confidence}) below minimum ({min_confidence})",
                    "alert_id": str(alert_id),
                    "confidence_id": str(confidence_id),
                    "qualification": qualification_result.to_dict()
                }

        open_trades = await self.get_open_trades()
        max_trades = self.config.get("max_open_trades", 1)
        if len(open_trades) >= max_trades:
            return {
                "action": "skip",
                "reason": f"max open trades ({max_trades}) reached",
                "alert_id": str(alert_id)
            }

        # If past last entry time, require user confirmation instead of auto-opening
        if requires_confirmation:
            return {
                "action": "requires_confirmation",
                "alert_id": str(alert_id),
                "alert": alert,
                "qualified_confidence": qualified_confidence,
                "qualification_tags": qualification_tags,
                "confidence_id": str(confidence_id) if confidence_id else None,
                "reason": "past last entry time"
            }

        # If require_approval is enabled, create pending order instead of opening immediately
        if require_approval:
            current_price = float(alert.get("price", 0))
            trade = await self.create_pending_trade(
                alert_id,
                alert,
                limit_price=current_price,
                entry_price_mode="limit_spx",
                confidence_id=confidence_id
            )
            return {
                "action": "pending",
                "trade_id": str(trade["id"]),
                "alert_id": str(alert_id),
                "confidence_id": str(confidence_id) if confidence_id else None,
                "trade": trade,
                "reason": "require_approval enabled"
            }

        trade = await self.open_trade(
            alert_id,
            alert,
            confidence_id=confidence_id,
            qualification_tags=qualification_tags,
            simulation_timestamp=simulation_timestamp
        )
        return {
            "action": "opened",
            "trade_id": str(trade["id"]),
            "alert_id": str(alert_id),
            "confidence_id": str(confidence_id) if confidence_id else None,
            "trade": trade
        }

    async def create_pending_trade(
            self,
            alert_id: UUID,
            alert: dict,
            limit_price: float,
            entry_price_mode: str = "limit_spx",
            confidence_id: UUID = None,
            account_name: str = None,
            ticker: str = None,
            target_mode: str = None,
            spx_profit_target: float = None,
            spx_stop_loss: float = None,
            breakeven_mode: str = None,
            spx_breakeven_price: float = None
    ) -> dict:
        """
        Create a pending limit order that will open when limit price is reached.

        Args:
            alert_id: Alert UUID
            alert: Alert data dict
            limit_price: SPX or option price to wait for
            entry_price_mode: 'limit_spx' or 'limit_option'
            confidence_id: UUID of confidence record
            account_name: Account to use
            ticker: Ticker symbol
            target_mode, spx_profit_target, etc: Trade parameters (same as open_trade)
        """
        # Determine account
        if account_name is None:
            account = self.trading_config.get_active_account()
            account_name = account.name
        else:
            account = self.trading_config.get_account(account_name)
            if not account:
                raise ValueError(f"Unknown account: {account_name}")

        ticker = ticker or alert.get("ticker") or account.default_ticker
        direction = alert.get("direction", "bullish")
        option_type = "call" if direction == "bullish" else "put"

        # Get mode config for defaults
        mode_name = self.config.get("default_mode", "scalper")
        modes = self.config.get("modes", {})
        mode_config = modes.get(mode_name, {})

        # Determine target_mode
        if target_mode is None:
            target_mode = mode_config.get("target_mode", "option_pct")

        # Determine breakeven_mode
        if breakeven_mode is None:
            be_config = mode_config.get("breakeven", {})
            breakeven_mode = be_config.get("mode", "option_pct")

        # Insert pending trade into database
        trade_id = await self.db.fetchval("""
            INSERT INTO trades (
                alert_id, confidence_id, ticker, direction, option_type,
                entry_price, strike, entry_option_price,
                status, entry_price_mode, limit_price,
                schwab_account, target_mode, breakeven_mode,
                spx_profit_target, spx_stop_loss, spx_breakeven_price,
                profit_target_pct, stop_loss_pct
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8,
                'pending', $9, $10,
                $11, $12, $13,
                $14, $15, $16,
                NULL, NULL
            ) RETURNING id
        """,
            alert_id, confidence_id, ticker, direction, option_type,
            Decimal(str(limit_price)), Decimal('0'), Decimal('0'),  # Placeholders
            entry_price_mode, Decimal(str(limit_price)),
            account_name, target_mode, breakeven_mode,
            Decimal(str(spx_profit_target)) if spx_profit_target else None,
            Decimal(str(spx_stop_loss)) if spx_stop_loss else None,
            Decimal(str(spx_breakeven_price)) if spx_breakeven_price else None
        )

        # Fetch the created pending trade
        trade = await self.db.fetchrow("SELECT * FROM trades WHERE id = $1", trade_id)

        log_info(f"⏳ Created pending {direction} order for {ticker} at SPX ${limit_price}")

        return dict(trade)

    async def open_trade(
            self,
            alert_id: UUID,
            alert: dict,
            confidence_id: UUID = None,
            qualification_tags: list = None,
            account_name: str = None,
            ticker: str = None,
            # NEW PARAMETERS (for manual trades to override)
            target_mode: str = None,
            spx_profit_target: float = None,
            spx_stop_loss: float = None,
            breakeven_mode: str = None,
            spx_breakeven_price: float = None,
            simulation_timestamp: datetime = None
    ) -> dict:
        """
        Open a new trade (simulated or live).

        Args:
            alert_id: Alert UUID
            alert: Alert data dict
            confidence_id: UUID of confidence record (replaces qualified_confidence)
            qualification_tags: List of qualification tag strings
            account_name: Account to use (uses active account if not specified)
            ticker: Ticker to trade (uses account default or alert ticker if not specified)
            target_mode: "spx_price" or "option_pct" (overrides config default)
            spx_profit_target: SPX profit target price (overrides config calculation)
            spx_stop_loss: SPX stop loss price (overrides config calculation)
            simulation_timestamp: Timestamp for historical simulation (if in simulation mode)
            breakeven_mode: "spx_price" or "option_pct" (overrides config default)
            spx_breakeven_price: SPX breakeven price (overrides config calculation)
        """
        # Determine account (use active if not specified)
        if account_name is None:
            account = self.trading_config.get_active_account()
            account_name = account.name
        else:
            account = self.trading_config.get_account(account_name)
            if not account:
                raise ValueError(f"Unknown account: {account_name}")
            if not account.enabled:
                raise ValueError(f"Account disabled: {account_name}")

        # Determine ticker (priority: parameter > alert > account default)
        ticker = ticker or alert.get("ticker") or account.default_ticker

        # Get Schwab client for this account
        schwab_client = self.schwab_clients.get(account_name)

        direction = alert.get("direction", "bullish")
        entry_price = Decimal(str(alert["price"]))
        tags = ",".join(qualification_tags) if qualification_tags else ""
        current_time = self._current_time()

        # Get ATM quote (returns tuple now)
        quote, option_symbol = await self._get_atm_quote(entry_price, direction, current_time, schwab_client, simulation_timestamp)

        trade_direction = "long"
        option_type = "call" if direction == "bullish" else "put"

        # Close opposite direction trades before opening new one
        open_trades = await self.get_open_trades(ticker)
        opposite_type = "put" if option_type == "call" else "call"

        for trade in open_trades:
            if trade["option_type"] == opposite_type:
                trade_client = self.schwab_clients.get(trade.get("schwab_account"))
                exit_quote = await self._get_option_quote(
                    entry_price,
                    trade["strike"],
                    trade["option_type"],
                    current_time,
                    trade.get("option_symbol"),
                    trade_client,
                    simulation_timestamp
                )
                await self.close_trade(
                    trade["id"],
                    entry_price,
                    exit_quote,
                    "direction_change"
                )
                log_info(f"Closed {opposite_type} trade due to direction change to {option_type}")

        # Get mode config
        mode_name = self.config.get("default_mode", "scalper")
        modes = self.config.get("modes", {})
        mode_config = modes.get(mode_name, {})

        # Get targets from mode config
        profit_target = mode_config.get("profit_target_pct")
        stop_loss = mode_config.get("stop_loss_pct", 30.0)

        # profit_target can be None for runner mode (no fixed target)
        profit_target_pct = Decimal(str(profit_target)) if profit_target is not None else None
        stop_loss_pct = Decimal(str(stop_loss))

        # Determine target_mode (manual override or config default)
        if target_mode is None:
            target_mode = mode_config.get("target_mode", "option_pct")

        # Calculate SPX targets if in spx_price mode and not manually provided
        if target_mode == "spx_price":
            if spx_profit_target is None:
                # Calculate from config offset
                profit_offset = mode_config.get("spx_profit_offset")
                if profit_offset is not None:
                    if direction == "bullish":
                        spx_profit_target = float(entry_price) + profit_offset
                    else:
                        spx_profit_target = float(entry_price) - profit_offset
                # else: None (runner mode - no fixed target)

            if spx_stop_loss is None:
                # Calculate from config offset
                stop_offset = mode_config.get("spx_stop_offset", -30)  # Default -30
                if direction == "bullish":
                    spx_stop_loss = float(entry_price) + stop_offset
                else:
                    spx_stop_loss = float(entry_price) - stop_offset

        # Determine breakeven mode (manual override or config default)
        if breakeven_mode is None:
            be_config = mode_config.get("breakeven", {})
            breakeven_mode = be_config.get("mode", "option_pct")

        # Calculate SPX breakeven price if in spx_price mode and not manually provided
        if breakeven_mode == "spx_price" and spx_breakeven_price is None:
            be_config = mode_config.get("breakeven", {})
            if be_config.get("enabled"):
                trigger_offset = be_config.get("trigger_offset", 20)
                if direction == "bullish":
                    spx_breakeven_price = float(entry_price) + trigger_offset
                else:
                    spx_breakeven_price = float(entry_price) - trigger_offset

        # Place real order if live trading is enabled
        entry_order_id = None
        is_live = False

        # CRITICAL SAFETY CHECK: Demo accounts NEVER place real orders
        if account.is_demo():
            if self.live_trading:
                log_warning(f"⚠️ SAFETY: Demo account '{account_name}' blocked from placing real orders")
            can_place_orders = False
        else:
            can_place_orders = self.live_trading and schwab_client and option_symbol

        if can_place_orders:
            try:
                order_result = schwab_client.place_option_order(
                    option_symbol=option_symbol,
                    direction="BUY",
                    quantity=1
                )
                entry_order_id = order_result.order_id
                is_live = True
                log_info(f"🔴 LIVE ORDER PLACED: {option_symbol} on {account_name}, Order ID: {entry_order_id}")
            except Exception as e:
                log_error(f"Failed to place live order: {e}")
                log_info("Falling back to simulated trade")

        # Determine price source: 'live' if we have schwab_client and option_symbol, else 'simulated'
        price_source = 'live' if (schwab_client and option_symbol) else 'simulated'

        # For simulated trades, calculate IV and Gamma if missing
        if price_source == 'simulated' and (not hasattr(quote, 'iv') or not hasattr(quote, 'gamma') or quote.iv is None or quote.gamma is None):
            try:
                from decimal import Decimal as D
                import math

                # Calculate IV and Gamma using Black-Scholes
                S = float(entry_price)
                K = float(quote.strike)
                option_price = float(quote.price)
                # Assume 0DTE with typical 2.5 hours to expiration for intraday entry
                T = (150 / (365 * 24 * 60))  # 150 minutes to years
                r = 0.0

                # Helper functions for Black-Scholes
                def norm_cdf(x):
                    return (1.0 + math.erf(x / math.sqrt(2.0))) / 2.0

                def black_scholes_call(S, K, T, r, sigma):
                    if T <= 0 or sigma <= 0:
                        return max(S - K, 0)
                    d1 = (math.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * math.sqrt(T))
                    d2 = d1 - sigma * math.sqrt(T)
                    return S * norm_cdf(d1) - K * math.exp(-r * T) * norm_cdf(d2)

                def calculate_iv(option_price, S, K, T, r, option_type):
                    """Newton-Raphson to find IV."""
                    def objective(sigma):
                        if option_type == 'call':
                            return black_scholes_call(S, K, T, r, sigma) - option_price
                        else:
                            return black_scholes_call(S, K, T, r, sigma) - (option_price + K * math.exp(-r * T) - S)

                    def vega_calc(sigma):
                        if T <= 0 or sigma <= 0:
                            return 0.0
                        d1 = (math.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * math.sqrt(T))
                        n_prime_d1 = (1 / math.sqrt(2 * math.pi)) * math.exp(-0.5 * d1 ** 2)
                        return S * math.sqrt(T) * n_prime_d1

                    sigma = 0.3  # Initial guess
                    for _ in range(100):
                        price_diff = objective(sigma)
                        if abs(price_diff) < 1e-6:
                            return sigma
                        v = vega_calc(sigma)
                        if v == 0:
                            return None
                        sigma = sigma - price_diff / v
                        if sigma <= 0:
                            sigma = 0.01
                    return sigma if abs(objective(sigma)) < 0.01 else None

                def calculate_gamma(S, K, T, r, sigma):
                    """Calculate gamma."""
                    if T <= 0 or sigma <= 0:
                        return None
                    sqrt_T = math.sqrt(T)
                    d1 = (math.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * sqrt_T)
                    n_prime_d1 = (1 / math.sqrt(2 * math.pi)) * math.exp(-0.5 * d1 ** 2)
                    return n_prime_d1 / (S * sigma * sqrt_T)

                # Calculate IV
                iv = calculate_iv(option_price, S, K, T, r, option_type)

                if iv and iv > 0 and iv <= 3.0:  # Sanity check
                    # Calculate Gamma
                    gamma = calculate_gamma(S, K, T, r, iv)

                    if gamma and gamma > 0:
                        # Add to quote object
                        quote.iv = D(str(iv))
                        quote.gamma = D(str(gamma))
                        log_info(f"Calculated Greeks for simulation: IV={iv:.4f}, Gamma={gamma:.6f}")

            except Exception as e:
                log_error(f"Failed to calculate Greeks for simulation: {e}")
                # Continue without Greeks

        # Capture config snapshot for audit trail
        config_snapshot = {
            "profit_target_pct": float(profit_target_pct) if profit_target_pct else None,
            "stop_loss_pct": float(stop_loss_pct),
            "max_open_trades": self.config.get("max_open_trades", 10),
            "default_mode": mode_name,
            "mode_config": mode_config,
            "breakeven": self.config.get("breakeven"),
            "eod_risk_close": self.config.get("eod_risk_close"),
            "signal_qualification": self.config.get("signal_qualification", {})
        }

        import json
        config_json = json.dumps(config_snapshot)

        # Fetch qualified confidence score from confidence record (for backward compatibility with TTS)
        qualified_confidence = None
        if confidence_id:
            confidence_row = await self.db.fetchrow("""
                SELECT qualified_score FROM confidences WHERE id = $1
            """, confidence_id)
            if confidence_row:
                qualified_confidence = confidence_row["qualified_score"]

        # Determine if this is a manual trade (no confidence_id means manually opened)
        is_manual = confidence_id is None

        trade = await self.db.fetchrow("""
                                       INSERT INTO trades (alert_id, ticker, schwab_account, direction, entry_price, confidence_id, manual,
                                                           option_type, strike, entry_option_price, entry_delta,
                                                           entry_time_value, entry_iv, entry_gamma,
                                                           profit_target_pct, stop_loss_pct, management_mode,
                                                           option_symbol, entry_order_id, is_live, tags, price_source, config_snapshot,
                                                           target_mode, spx_profit_target, spx_stop_loss,
                                                           breakeven_mode, spx_breakeven_price)
                                       VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19, $20, $21, $22, $23, $24, $25, $26, $27, $28)
                                       RETURNING *
                                       """,
                                       alert_id,
                                       ticker,
                                       account_name,
                                       trade_direction,
                                       entry_price,
                                       confidence_id,
                                       is_manual,
                                       option_type,
                                       quote.strike,
                                       quote.price,
                                       quote.delta,
                                       quote.extrinsic,
                                       quote.iv if hasattr(quote, 'iv') else None,
                                       quote.gamma if hasattr(quote, 'gamma') else None,
                                       profit_target_pct,
                                       stop_loss_pct,
                                       mode_name,
                                       option_symbol,
                                       entry_order_id,
                                       is_live,
                                       tags,
                                       price_source,
                                       config_json,
                                       target_mode,
                                       Decimal(str(spx_profit_target)) if spx_profit_target is not None else None,
                                       Decimal(str(spx_stop_loss)) if spx_stop_loss is not None else None,
                                       breakeven_mode,
                                       Decimal(str(spx_breakeven_price)) if spx_breakeven_price is not None else None
                                       )

        # Mark the alert as having triggered a trade
        await self.db.execute(
            "UPDATE trade_alerts SET traded = TRUE WHERE id = $1",
            alert_id
        )

        data_source = "LIVE" if schwab_client else "SIM"
        trading_mode = "🔴 REAL" if is_live else "SIM"

        # Build log message with SPX targets if in spx_price mode
        if target_mode == "spx_price":
            target_str = f"${spx_profit_target:.2f}" if spx_profit_target else "runner"
            stop_str = f"${spx_stop_loss:.2f}" if spx_stop_loss else "N/A"
            log_info(
                f"[{data_source}/{trading_mode}] Opened trade: {option_type.upper()} {quote.strike} @ ${quote.price:.2f} "
                f"(underlying: {entry_price}, mode: {mode_name}, target_mode: spx_price, "
                f"target: {target_str}, stop: {stop_str})"
            )
        else:
            log_info(
                f"[{data_source}/{trading_mode}] Opened trade: {option_type.upper()} {quote.strike} @ ${quote.price:.2f} "
                f"(underlying: {entry_price}, confidence: {qualified_confidence}, mode: {mode_name})"
            )

        return dict(trade)

    async def check_open_trades(self, ticker: str, current_price: float, simulation_timestamp: datetime = None) -> list:
        """
        Check open trades against current price for stop/target based on management mode.

        Args:
            ticker: Ticker symbol
            current_price: Current underlying price
            simulation_timestamp: Timestamp for historical simulation (if in simulation mode)
        """
        log_debug(f"check_open_trades: ticker={ticker}, price={current_price}, simulation_timestamp={simulation_timestamp}")

        # Get ALL open trades - both simulation and live need SPX price monitoring
        # (live trades with SPX-based stops can't rely solely on broker orders)
        open_trades = await self.get_open_trades(ticker, include_live=True)
        log_debug(f"Found {len(open_trades)} open trades for {ticker}")

        closed = []
        current_time = self._current_time()
        now = self._now()

        # Calculate minutes to close for time decay
        market_close_dt = datetime.combine(date.today(), self.market_close)
        market_close_dt = self.tz.localize(market_close_dt)
        minutes_to_close = (market_close_dt - now).total_seconds() / 60
        scale_out_pct = self.config.get("scale_out_pct", 100)

        for trade in open_trades:
            entry_option_price = float(trade["entry_option_price"])
            strike = Decimal(str(trade["strike"]))
            option_type = trade["option_type"]
            breakeven_triggered = trade.get("breakeven_triggered", False)
            peak_pnl = float(trade.get("peak_pnl_pct", 0) or 0)

            # Get mode config for this trade
            trade_mode = trade.get("management_mode") or self.default_mode
            mode_config = self.get_mode_config(trade_mode)

            # Get stop/target from trade or mode
            profit_target = float(trade["profit_target_pct"]) if trade["profit_target_pct"] else None
            stop_loss = float(trade["stop_loss_pct"])

            # Get current option price
            trade_client = self.schwab_clients.get(trade.get("schwab_account"))
            quote = await self._get_option_quote(
                Decimal(str(current_price)),
                strike,
                option_type,
                current_time,
                trade.get("option_symbol"),
                trade_client,
                simulation_timestamp
            )
            current_option_price = float(quote.price)

            # Calculate P&L
            pnl_pct = calculate_pnl_pct(entry_option_price, current_option_price)

            # Track peak P&L
            if pnl_pct > peak_pnl:
                peak_pnl = pnl_pct
                await self.db.execute(
                    "UPDATE trades SET peak_pnl_pct = $1 WHERE id = $2",
                    Decimal(str(peak_pnl)), trade["id"]
                )

            # Track max drawdown
            current_drawdown = float(trade.get("max_drawdown_pct", 0) or 0)
            if pnl_pct < current_drawdown:
                await self.db.execute(
                    "UPDATE trades SET max_drawdown_pct = $1 WHERE id = $2",
                    Decimal(str(pnl_pct)), trade["id"]
                )

            # Check option price stops/targets FIRST (highest priority)
            exit_reason = None
            stop_loss_option_price = trade.get("stop_loss_option_price")
            profit_target_option_price = trade.get("profit_target_option_price")

            if profit_target_option_price is not None:
                profit_target_option_price = float(profit_target_option_price)
                if current_option_price >= profit_target_option_price:
                    exit_reason = "option_price_target"

            if stop_loss_option_price is not None and exit_reason is None:
                stop_loss_option_price = float(stop_loss_option_price)
                if current_option_price <= stop_loss_option_price:
                    exit_reason = "option_price_stop"

            # If option price stop/target hit, close immediately
            if exit_reason:
                closed_trade = await self.close_trade(
                    trade["id"],
                    Decimal(str(current_price)),
                    quote,
                    exit_reason
                )
                closed.append(closed_trade)
                continue

            # Check exit conditions - branch by target_mode
            trade_target_mode = trade.get("target_mode", "option_pct")
            log_debug(f"Trade {trade['id']}: target_mode={trade_target_mode}, spx_stop={trade.get('spx_stop_loss')}, spx_target={trade.get('spx_profit_target')}")

            if trade_target_mode == "spx_price":
                # Use SPX price-based exit logic
                exit_result = self._check_spx_price_exit(
                    trade=dict(trade),
                    current_spx_price=current_price,
                    pnl_pct=pnl_pct,
                    peak_pnl_pct=peak_pnl,
                    minutes_to_close=minutes_to_close,
                    mode_config=mode_config
                )
            else:
                # Use option % based exit logic (legacy)
                exit_result = check_exit_conditions(
                    pnl_pct=pnl_pct,
                    peak_pnl_pct=peak_pnl,
                    profit_target=profit_target,
                    stop_loss=stop_loss,
                    mode_config=mode_config,
                    breakeven_triggered=breakeven_triggered,
                    minutes_to_close=minutes_to_close,
                    num_open_trades=len(open_trades),
                    scale_out_pct=scale_out_pct
                )

            # Update breakeven status if just triggered
            if exit_result.breakeven_just_triggered:
                await self.db.execute(
                    "UPDATE trades SET breakeven_triggered = TRUE WHERE id = $1",
                    trade["id"]
                )
                log_info(f"🔒 Break even triggered for {option_type.upper()} {strike} at {pnl_pct:.1f}%")

            if exit_result.should_exit:
                closed_trade = await self.close_trade(
                    trade["id"],
                    Decimal(str(current_price)),
                    quote,
                    exit_result.exit_reason
                )
                closed.append(closed_trade)

        return closed

    async def check_pending_trades(self, ticker: str, current_price: float) -> list:
        """
        Check pending limit orders and trigger them when limit price is reached.

        Args:
            ticker: Ticker symbol
            current_price: Current SPX price

        Returns:
            List of trades that were triggered and opened
        """
        # Query for pending trades
        pending_trades = await self.db.fetch("""
            SELECT * FROM trades
            WHERE ticker = $1
            AND status = 'pending'
            ORDER BY opened_at DESC
        """, ticker)

        if not pending_trades:
            return []

        log_debug(f"Checking {len(pending_trades)} pending trades for {ticker} at ${current_price:.2f}")
        triggered = []

        for pending in pending_trades:
            limit_price = float(pending["limit_price"])
            direction = pending["direction"]
            entry_price_mode = pending.get("entry_price_mode", "limit_spx")

            # Check if limit price is hit
            should_trigger = False

            if entry_price_mode == "limit_spx":
                if direction == "bullish":
                    # Bullish: trigger when price drops to or below limit
                    should_trigger = current_price <= limit_price
                else:
                    # Bearish: trigger when price rises to or above limit
                    should_trigger = current_price >= limit_price

            if should_trigger:
                log_info(f"⚡ Triggering pending {direction} order at SPX ${current_price:.2f} (limit: ${limit_price:.2f})")

                # Delete pending trade
                await self.db.execute("DELETE FROM trades WHERE id = $1", pending["id"])

                # Open the actual trade with current price
                trade = await self.open_trade(
                    pending["alert_id"],
                    {
                        "ticker": ticker,
                        "direction": direction,
                        "price": current_price,
                    },
                    confidence_id=pending.get("confidence_id"),
                    account_name=pending.get("schwab_account"),
                    ticker=ticker,
                    target_mode=pending.get("target_mode"),
                    spx_profit_target=float(pending["spx_profit_target"]) if pending.get("spx_profit_target") else None,
                    spx_stop_loss=float(pending["spx_stop_loss"]) if pending.get("spx_stop_loss") else None,
                    breakeven_mode=pending.get("breakeven_mode"),
                    spx_breakeven_price=float(pending["spx_breakeven_price"]) if pending.get("spx_breakeven_price") else None
                )

                triggered.append(trade)

        return triggered

    async def check_live_trades(self, ticker: str) -> list:
        """
        Check live trades by querying broker order status.

        This is the LIVE trading path - uses broker API to check order fills,
        not price monitoring. For simulation, use check_open_trades() instead.

        Args:
            ticker: Ticker symbol to check trades for

        Returns:
            List of closed trades (if any stop/target orders filled)
        """
        # Query for live trades only
        live_trades = await self.db.fetch("""
            SELECT * FROM trades
            WHERE ticker = $1
            AND status = 'open'
            AND is_live = TRUE
            ORDER BY opened_at DESC
        """, ticker)

        if not live_trades:
            return []

        log_debug(f"Checking {len(live_trades)} live trades for {ticker}")
        closed = []

        for trade in live_trades:
            account_hash = trade.get("schwab_account")
            if not account_hash:
                log_warning(f"Trade {trade['id']} missing schwab_account, skipping")
                continue

            # Get broker client for this account
            broker = self.schwab_clients.get(account_hash)
            if not broker:
                log_warning(f"No broker client for account {account_hash}")
                continue

            # Check if stop-loss order filled
            stop_order_id = trade.get("stop_order_id")
            if stop_order_id:
                try:
                    # TODO: Implement broker.get_order_status()
                    # For now, this is a stub
                    log_debug(f"TODO: Check stop order {stop_order_id} status")
                    # status = broker.get_order_status(stop_order_id, account_hash)
                    # if status.status == OrderStatus.FILLED:
                    #     closed_trade = await self._close_live_trade(
                    #         trade, "stop_filled", status.fill_price
                    #     )
                    #     closed.append(closed_trade)
                    #     continue
                except Exception as e:
                    log_error(f"Error checking stop order {stop_order_id}: {e}")

            # Check if take-profit order filled
            target_order_id = trade.get("target_order_id")
            if target_order_id:
                try:
                    # TODO: Implement broker.get_order_status()
                    log_debug(f"TODO: Check target order {target_order_id} status")
                    # status = broker.get_order_status(target_order_id, account_hash)
                    # if status.status == OrderStatus.FILLED:
                    #     closed_trade = await self._close_live_trade(
                    #         trade, "target_filled", status.fill_price
                    #     )
                    #     closed.append(closed_trade)
                    #     continue
                except Exception as e:
                    log_error(f"Error checking target order {target_order_id}: {e}")

            # Check if breakeven should be triggered (requires current price)
            # TODO: Implement breakeven order replacement
            # if not trade.get("breakeven_triggered"):
            #     current_price = broker.get_underlying_price(ticker)
            #     # Check if breakeven threshold reached
            #     # If yes: cancel stop order, place new stop at breakeven price

            # Check if trailing stop should be updated
            # TODO: Implement trailing stop updates
            # mode = trade.get("management_mode")
            # if mode == "trailing":
            #     # Check if trailing stop needs adjustment
            #     # If yes: cancel old stop, place new stop at trailing price

        return closed

    async def close_trade(
        self,
        trade_id: UUID,
        exit_underlying: Decimal,
        exit_quote: OptionQuote,
        reason: str
    ) -> dict:
        """Close an open trade (simulated or live)."""
        trade = await self.db.fetchrow("SELECT * FROM trades WHERE id = $1", trade_id)

        underlying_pnl = exit_underlying - trade["entry_price"]
        option_pnl, option_pnl_pct, option_pnl_dollars = calculate_pnl(
            trade["entry_option_price"],
            exit_quote.price,
            use_decimal=True
        )

        # For simulated trades, calculate IV and Gamma if missing
        price_source = trade.get("price_source", "schwab")
        if price_source == 'simulated' and (not hasattr(exit_quote, 'iv') or not hasattr(exit_quote, 'gamma') or exit_quote.iv is None or exit_quote.gamma is None):
            try:
                from decimal import Decimal as D
                import math

                # Calculate IV and Gamma using Black-Scholes
                S = float(exit_underlying)
                K = float(trade["strike"])
                option_price = float(exit_quote.price)
                option_type = trade["option_type"]

                # Estimate time to expiration at exit
                # For 0DTE, assume minimal time remaining (e.g., 30 minutes)
                T = (30 / (365 * 24 * 60))  # 30 minutes to years
                r = 0.0

                # Helper functions for Black-Scholes
                def norm_cdf(x):
                    return (1.0 + math.erf(x / math.sqrt(2.0))) / 2.0

                def black_scholes_call(S, K, T, r, sigma):
                    if T <= 0 or sigma <= 0:
                        return max(S - K, 0)
                    d1 = (math.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * math.sqrt(T))
                    d2 = d1 - sigma * math.sqrt(T)
                    return S * norm_cdf(d1) - K * math.exp(-r * T) * norm_cdf(d2)

                def calculate_iv(option_price, S, K, T, r, option_type):
                    def objective(sigma):
                        if option_type == 'call':
                            return black_scholes_call(S, K, T, r, sigma) - option_price
                        else:
                            return black_scholes_call(S, K, T, r, sigma) - (option_price + K * math.exp(-r * T) - S)

                    def vega_calc(sigma):
                        if T <= 0 or sigma <= 0:
                            return 0.0
                        d1 = (math.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * math.sqrt(T))
                        n_prime_d1 = (1 / math.sqrt(2 * math.pi)) * math.exp(-0.5 * d1 ** 2)
                        return S * math.sqrt(T) * n_prime_d1

                    sigma = 0.3  # Initial guess
                    for _ in range(100):
                        price_diff = objective(sigma)
                        if abs(price_diff) < 1e-6:
                            return sigma
                        v = vega_calc(sigma)
                        if v == 0:
                            return None
                        sigma = sigma - price_diff / v
                        if sigma <= 0:
                            sigma = 0.01
                    return sigma if abs(objective(sigma)) < 0.01 else None

                def calculate_gamma(S, K, T, r, sigma):
                    if T <= 0 or sigma <= 0:
                        return None
                    sqrt_T = math.sqrt(T)
                    d1 = (math.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * sqrt_T)
                    n_prime_d1 = (1 / math.sqrt(2 * math.pi)) * math.exp(-0.5 * d1 ** 2)
                    return n_prime_d1 / (S * sigma * sqrt_T)

                # Calculate IV
                iv = calculate_iv(option_price, S, K, T, r, option_type)

                if iv and iv > 0 and iv <= 3.0:  # Sanity check
                    gamma = calculate_gamma(S, K, T, r, iv)
                    if gamma and gamma > 0:
                        exit_quote.iv = D(str(iv))
                        exit_quote.gamma = D(str(gamma))
                        log_info(f"Calculated exit Greeks for simulation: IV={iv:.4f}, Gamma={gamma:.6f}")

            except Exception as e:
                log_error(f"Failed to calculate exit Greeks for simulation: {e}")

        # Get Schwab client for this trade's account
        trade_client = self.schwab_clients.get(trade.get("schwab_account"))

        # Update max drawdown if final P&L is worse than previous drawdown
        current_drawdown = float(trade.get("max_drawdown_pct") or 0)
        final_pnl_pct = float(option_pnl_pct)

        # If final P&L is negative and worse than current drawdown, update it
        if final_pnl_pct < current_drawdown:
            max_drawdown_pct = final_pnl_pct
        else:
            max_drawdown_pct = current_drawdown

        # Place real exit order if this is a live trade
        exit_order_id = None
        if trade.get("is_live") and trade_client and trade.get("option_symbol"):
            try:
                order_result = trade_client.place_option_order(
                    option_symbol=trade["option_symbol"],
                    direction="SELL",
                    quantity=1
                )
                exit_order_id = order_result.order_id
                log_info(f"🔴 LIVE EXIT ORDER PLACED: {trade['option_symbol']}, Order ID: {exit_order_id}")
            except Exception as e:
                log_error(f"Failed to place live exit order: {e}")

        updated = await self.db.fetchrow("""
            UPDATE trades
            SET closed_at = NOW(),
                exit_price = $1,
                exit_option_price = $2,
                exit_iv = $3,
                exit_gamma = $4,
                exit_reason = $5,
                underlying_pnl = $6,
                option_pnl_pct = $7,
                option_pnl_dollars = $8,
                exit_order_id = $9,
                max_drawdown_pct = $10,
                status = 'closed'
            WHERE id = $11
            RETURNING *
        """,
            exit_underlying,
            exit_quote.price,
            exit_quote.iv if hasattr(exit_quote, 'iv') else None,
            exit_quote.gamma if hasattr(exit_quote, 'gamma') else None,
            reason,
            underlying_pnl,
            option_pnl_pct,
            option_pnl_dollars,
            exit_order_id,
            Decimal(str(max_drawdown_pct)),
            trade_id
        )

        data_source = "LIVE" if trade_client else "SIM"
        trading_mode = "🔴 REAL" if trade.get("is_live") else "SIM"
        log_info(
            f"[{data_source}/{trading_mode}] Closed trade ({reason}): {trade['option_type'].upper()} {trade['strike']} "
            f"@ ${exit_quote.price:.2f} (P&L: {option_pnl_pct:+.1f}%, ${option_pnl_dollars:+.2f})",
            "💰" if option_pnl_pct > 0 else "📉"
        )

        return dict(updated)

    async def close_all_eod(self, current_price: float, simulation_timestamp: datetime = None) -> list:
        """
        Close all open trades at end of day using settlement.

        Args:
            current_price: Settlement price
            simulation_timestamp: Timestamp for historical simulation (if in simulation mode)
        """
        current_price = Decimal(str(current_price))
        expiry_time = self.market_close
        closed_trades = []

        open_trades = await self.db.fetch("SELECT * FROM trades WHERE status = 'open'")

        for trade in open_trades:
            trade_client = self.schwab_clients.get(trade.get("schwab_account"))
            exit_quote = await self._get_option_quote(
                underlying=current_price,
                strike=trade["strike"],
                option_type=trade["option_type"],
                current_time=expiry_time,
                option_symbol=trade.get("option_symbol"),
                schwab_client=trade_client,
                simulation_timestamp=simulation_timestamp
            )

            result = await self.close_trade(
                trade["id"],
                current_price,
                exit_quote,
                "settlement"
            )
            closed_trades.append(result)

        if closed_trades:
            log_info(f"Settlement: Closed {len(closed_trades)} positions at intrinsic value")

        return closed_trades

    async def close_risky_eod_positions(self, current_price: float, simulation_timestamp: datetime = None) -> list:
        """
        Close positions near expiry that aren't sufficiently ITM.

        Args:
            current_price: Current underlying price
            simulation_timestamp: Timestamp for historical simulation (if in simulation mode)
        """
        risk_config = self.config.get("eod_risk_close", {})
        if not risk_config.get("enabled", False):
            return []

        minutes_before = risk_config.get("minutes_before_close", 1)
        risk_time = (datetime.combine(date.today(), self.market_close) -
                     timedelta(minutes=minutes_before)).time()

        current = self._current_time()
        if current < risk_time:
            return []

        current_price_dec = Decimal(str(current_price))
        min_itm = Decimal(str(risk_config.get("min_itm_points", 5.0)))
        closed = []

        open_trades = await self.get_open_trades()

        for trade in open_trades:
            strike = trade["strike"]
            option_type = trade["option_type"]

            if option_type == "call":
                itm_amount = current_price_dec - strike
            else:
                itm_amount = strike - current_price_dec

            if itm_amount < min_itm:
                trade_client = self.schwab_clients.get(trade.get("schwab_account"))
                exit_quote = await self._get_option_quote(
                    current_price_dec,
                    strike,
                    option_type,
                    current,
                    trade.get("option_symbol"),
                    trade_client,
                    simulation_timestamp
                )

                result = await self.close_trade(
                    trade["id"],
                    current_price_dec,
                    exit_quote,
                    "eod_risk"
                )
                closed.append(result)
                log_info(
                    f"Closed {option_type} {strike} for EOD risk management "
                    f"({itm_amount:.1f} pts ITM, need {min_itm})"
                )

        return closed

    # =========================================================================
    # Reporting
    # =========================================================================

    async def generate_daily_report(self, report_date: date = None) -> dict:
        """Generate daily trading report."""
        if report_date is None:
            report_date = date.today()

        trades = await self.db.fetch("""
                                     SELECT *
                                     FROM trades
                                     WHERE DATE(opened_at AT TIME ZONE $1) = $2
                                       AND status = 'closed'
                                     """, str(self.tz), report_date)

        if not trades:
            return {
                "date": report_date.isoformat(),
                "total_trades": 0,
                "message": "No trades today"
            }

        # Categorize trades
        wins = [t for t in trades if t["option_pnl_pct"] > 0]
        breakevens = [t for t in trades if t["exit_reason"] == "breakeven"]
        losses = [t for t in trades if t["option_pnl_pct"] <= 0 and t["exit_reason"] != "breakeven"]

        # Count live vs demo trades
        live_trades = [t for t in trades if t.get("is_live", False)]
        demo_trades = [t for t in trades if not t.get("is_live", False)]

        total_pnl_pct = sum(t["option_pnl_pct"] for t in trades)
        total_pnl_dollars = sum(t["option_pnl_dollars"] for t in trades)

        # Avg win/loss excludes breakevens
        avg_win = sum(t["option_pnl_pct"] for t in wins) / len(wins) if wins else Decimal("0")
        avg_loss = sum(t["option_pnl_pct"] for t in losses) / len(losses) if losses else Decimal("0")

        # Profit factor based on wins vs actual losses
        gross_wins = sum(t["option_pnl_pct"] for t in wins)
        gross_losses = abs(sum(t["option_pnl_pct"] for t in losses))
        profit_factor = round(float(gross_wins / gross_losses), 2) if gross_losses > 0 else 999.99

        # Win rate excludes breakevens (wins / decisions that weren't scratched)
        decisions = len(wins) + len(losses)
        win_rate = round(100 * len(wins) / decisions) if decisions > 0 else 0

        report = {
            "date": report_date.isoformat(),
            "total_trades": len(trades),
            "live_trades": len(live_trades),
            "demo_trades": len(demo_trades),
            "wins": len(wins),
            "losses": len(losses),
            "breakevens": len(breakevens),
            "total_pnl_pct": round(float(total_pnl_pct)),
            "total_pnl_dollars": round(float(total_pnl_dollars)),
            "win_rate": win_rate,
            "avg_win_pct": round(float(avg_win)),
            "avg_loss_pct": round(float(avg_loss)),
            "profit_factor": profit_factor,
            "largest_win_pct": round(float(max(t["option_pnl_pct"] for t in trades))),
            "largest_loss_pct": round(float(min(t["option_pnl_pct"] for t in trades))),
        }

        await self.db.execute("""
                              INSERT INTO daily_reports (report_date, total_trades, wins, losses, breakevens, win_rate,
                                                         total_pnl_pct, total_pnl_dollars, avg_win_pct, avg_loss_pct,
                                                         profit_factor, largest_win_pct, largest_loss_pct)
                              VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
                              ON CONFLICT (report_date) DO UPDATE SET total_trades      = $2,
                                                                      wins              = $3,
                                                                      losses            = $4,
                                                                      breakevens        = $5,
                                                                      win_rate          = $6,
                                                                      total_pnl_pct     = $7,
                                                                      total_pnl_dollars = $8,
                                                                      avg_win_pct       = $9,
                                                                      avg_loss_pct      = $10,
                                                                      profit_factor     = $11,
                                                                      largest_win_pct   = $12,
                                                                      largest_loss_pct  = $13,
                                                                      generated_at      = NOW()
                              """,
                              report_date,
                              report["total_trades"],
                              report["wins"],
                              report["losses"],
                              report["breakevens"],
                              Decimal(str(report["win_rate"])),
                              Decimal(str(report["total_pnl_pct"])),
                              Decimal(str(report["total_pnl_dollars"])),
                              Decimal(str(report["avg_win_pct"])),
                              Decimal(str(report["avg_loss_pct"])),
                              Decimal(str(report["profit_factor"])),
                              Decimal(str(report["largest_win_pct"])),
                              Decimal(str(report["largest_loss_pct"]))
                              )

        log_info(
            f"Daily report: {report['total_trades']} trades, "
            f"{report['win_rate']}% win rate, "
            f"{report['breakevens']} break evens, "
            f"${report['total_pnl_dollars']:+.2f} P&L"
        )

        return report

    # =========================================================================
    # TTS Formatting
    # =========================================================================

    def format_report_for_tts(self, report: dict) -> str:
        """Format daily report for TTS announcement."""
        if report.get("total_trades", 0) == 0:
            return "No trades completed today."

        pnl_word = "profit" if report["total_pnl_dollars"] >= 0 else "loss"

        be_text = f"{report['breakevens']} break even, " if report.get('breakevens', 0) > 0 else ""

        return (
            f"Daily summary. {report['total_trades']} trades. "
            f"{report['wins']} wins, {report['losses']} losses, {be_text}"
            f"{report['win_rate']:.0f} percent win rate. "
            f"Total {pnl_word}: {abs(report['total_pnl_dollars']):.0f} dollars. "
            f"Profit factor: {report['profit_factor']:.1f}."
        )

    async def format_trade_open_for_tts(self, trade: dict) -> str:
        """Format trade open for TTS announcement."""
        mode = trade.get("management_mode", self.default_mode)

        # Fetch confidence if this trade has a confidence_id
        confidence_text = ""
        if trade.get("confidence_id"):
            confidence_row = await self.db.fetchrow("""
                SELECT qualified_score FROM confidences WHERE id = $1
            """, trade["confidence_id"])
            if confidence_row:
                confidence_text = f"Confidence {confidence_row['qualified_score']}. "

        return (
            f"Opened {trade['option_type']} at {trade['strike']:.0f} strike "
            f"for {trade['entry_option_price']:.2f} dollars. "
            f"{confidence_text}Mode {mode}."
        )

    def format_trade_close_for_tts(self, trade: dict) -> str:
        """Format trade close for TTS announcement."""
        pnl_word = "profit" if trade["option_pnl_dollars"] >= 0 else "loss"
        reason_map = {
            "target": "target hit",
            "stop_loss": "stop loss",
            "breakeven": "break even stop",
            "trailing_stop": "trailing stop",
            "eod_close": "end of day",
            "eod_risk": "E O D risk close",
            "settlement": "settlement",
            "direction_change": "direction change",
            "manual": "manually closed",
            "spx_target": "S P X target hit",
            "spx_stop": "S P X stop loss",
            "spx_breakeven": "S P X break even stop",
            "option_price_target": "option price target",
            "option_price_stop": "option price stop"
        }
        reason_text = reason_map.get(trade["exit_reason"], trade["exit_reason"])

        return (
            f"Closed {trade['option_type']} at {trade['strike']:.0f}. "
            f"{reason_text}. "
            f"{abs(trade['option_pnl_pct']):.0f} percent {pnl_word}. "
            f"{abs(trade['option_pnl_dollars']):.0f} dollars."
        )
