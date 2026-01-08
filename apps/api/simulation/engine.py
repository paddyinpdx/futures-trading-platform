"""
Simulation Engine for Keryx

Simulates historical trading data as if happening in real-time.
Useful for testing, validation, and strategy optimization.
"""

import asyncio
from datetime import datetime
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional
from uuid import UUID, uuid4

import asyncpg

from core.historical_time_context import HistoricalTimeContext
from utils.logger import log_debug, log_error, log_info, log_warning


class SimulationEngine:
    """
    Simulates historical trading sessions by processing stored events chronologically.

    Features:
    - Time travel: overrides trading engine's clock
    - Speed control: 0.1x to 10x playback speed
    - Pause/resume: control playback
    - Progress tracking: monitor replay progress
    - Event merging: combines alerts, prices, levels chronologically
    """

    def __init__(
        self,
        db_pool: asyncpg.Pool,
        trading_engine,
        broadcast_func: Callable,
        tts_func: Optional[Callable] = None,
    ):
        """
        Initialize replay engine.

        Args:
            db_pool: Database connection pool
            trading_engine: TradingEngine instance to control
            broadcast_func: Async function to broadcast WebSocket messages
            tts_func: Optional function to generate and broadcast TTS audio
        """
        self.db = db_pool
        self.trading_engine = trading_engine
        self.broadcast = broadcast_func
        self.tts_func = tts_func

        # Replay state
        self.session_id: Optional[UUID] = None
        self.simulation_clock: Optional[datetime] = None
        self.speed: float = 1.0
        self.status: str = "stopped"  # running, paused, stopped
        self.task: Optional[asyncio.Task] = None

        # Original time methods (for restoring)
        self.original_now: Optional[Callable] = None
        self.original_current_time: Optional[Callable] = None

        # Progress tracking
        self.total_events: int = 0
        self.processed_events: int = 0

        log_info("SimulationEngine initialized")

    async def start_replay(
        self, start_time: datetime, end_time: datetime, speed: float = 1.0
    ) -> UUID:
        """
        Start a new simulation session.

        Args:
            start_time: Start of replay period
            end_time: End of replay period
            speed: Playback speed multiplier (0.1 to 10.0)

        Returns:
            Session UUID
        """
        if self.status == "running":
            raise RuntimeError("Replay already running. Stop current session first.")

        # Validate inputs
        if start_time >= end_time:
            raise ValueError("start_time must be before end_time")

        speed = max(0.1, min(10.0, speed))
        self.speed = speed

        # Create session in database
        self.session_id = await self._create_session(start_time, end_time, speed)

        # Clear any open replay trades from previous sessions
        await self._clear_replay_trades()

        # Check for data gaps before starting replay
        log_info(f"Checking data coverage from {start_time} to {end_time}...")
        gap_report = await self._check_data_gaps(start_time, end_time)

        # Warn about gaps but allow proceeding unless critical
        if gap_report["status"] == "blocked":
            raise RuntimeError(f"Cannot start replay: {gap_report['message']}")
        elif gap_report["status"] == "warning":
            log_warning(f"Data gaps detected: {gap_report['message']}")

        # Broadcast gap report to frontend
        await self.broadcast(
            {
                "type": "replay_gaps_detected",
                "session_id": str(self.session_id),
                "gap_report": gap_report,
            }
        )

        # Load all events for time range
        log_info(f"Loading events from {start_time} to {end_time}...")
        events = await self._load_events(start_time, end_time)
        self.total_events = len(events)
        self.processed_events = 0

        log_info(f"Loaded {self.total_events} events for replay")

        # Patch trading engine's time methods
        self._patch_time_methods()

        # Set initial replay clock
        self.simulation_clock = start_time
        self.status = "running"

        # Start replay loop in background
        self.task = asyncio.create_task(self._replay_loop(events))

        # Broadcast started event
        await self.broadcast(
            {
                "type": "simulation_started",
                "session_id": str(self.session_id),
                "start_time": start_time.isoformat(),
                "end_time": end_time.isoformat(),
                "speed": speed,
            }
        )

        log_info(f"Simulator started: session={self.session_id}, speed={speed}x")

        return self.session_id

    async def _create_session(self, start_time: datetime, end_time: datetime, speed: float) -> UUID:
        """Create a new simulation session in database."""
        session_id = uuid4()

        await self.db.execute(
            """
            INSERT INTO simulator_sessions (
                id, start_time, end_time, speed, status, current_simulation_time
            )
            VALUES ($1, $2, $3, $4, $5, $6)
        """,
            session_id,
            start_time,
            end_time,
            Decimal(str(speed)),
            "running",
            start_time,
        )

        return session_id

    async def _clear_replay_trades(self):
        """Clear any open replay trades from previous sessions."""
        await self.db.execute("""
            DELETE FROM trades WHERE is_simulator = TRUE AND status = 'open'
        """)

    async def _check_data_gaps(self, start_time: datetime, end_time: datetime) -> Dict[str, Any]:
        """
        Check for data gaps in the replay time range.

        Args:
            start_time: Start of replay period
            end_time: End of replay period

        Returns:
            Gap report dictionary with status, message, and detected gaps
        """
        from data_gap_detector import DataGapDetector

        detector = DataGapDetector(self.db)

        # Convert datetime to date for gap checking
        start_date = start_time.date()
        end_date = end_time.date()

        # Run gap detection
        report = await detector.generate_gap_report(start_date, end_date, ticker="SPX")

        return report

    async def _load_events(self, start_time: datetime, end_time: datetime) -> List[Dict[str, Any]]:
        """
        Load all events (alerts, prices, levels) sorted chronologically.

        Returns:
            List of events sorted by timestamp
        """
        events = []

        # Load trade alerts
        alerts = await self.db.fetch(
            """
            SELECT
                created_at as timestamp,
                'alert' as event_type,
                id,
                ticker,
                source,
                message,
                direction,
                confidence,
                price
            FROM trade_alerts
            WHERE created_at BETWEEN $1 AND $2
            ORDER BY created_at
        """,
            start_time,
            end_time,
        )

        for alert in alerts:
            events.append({"timestamp": alert["timestamp"], "type": "alert", "data": dict(alert)})

        log_debug(f"Loaded {len(alerts)} trade alerts")

        # Load price snapshots
        prices = await self.db.fetch(
            """
            SELECT
                created_at as timestamp,
                'price' as event_type,
                ticker,
                price,
                source
            FROM underlying_prices
            WHERE created_at BETWEEN $1 AND $2
            ORDER BY created_at
        """,
            start_time,
            end_time,
        )

        for price in prices:
            events.append({"timestamp": price["timestamp"], "type": "price", "data": dict(price)})

        log_debug(f"Loaded {len(prices)} price snapshots")

        # Load level updates
        levels = await self.db.fetch(
            """
            SELECT
                created_at as timestamp,
                'level' as event_type,
                ticker,
                name,
                price,
                source,
                display_name
            FROM levels
            WHERE created_at BETWEEN $1 AND $2
            ORDER BY created_at
        """,
            start_time,
            end_time,
        )

        for level in levels:
            events.append({"timestamp": level["timestamp"], "type": "level", "data": dict(level)})

        log_debug(f"Loaded {len(levels)} level updates")

        # Sort all events chronologically
        events.sort(key=lambda e: e["timestamp"])

        return events

    def _patch_time_methods(self):
        """Override trading engine's time to use replay clock."""
        self.original_now = self.trading_engine._now
        self.original_current_time = self.trading_engine._current_time

        # Replace with replay time
        self.trading_engine._now = lambda: self.simulation_clock
        self.trading_engine._current_time = lambda: self.simulation_clock.time()

        log_debug("Patched trading engine time methods")

    def _unpatch_time_methods(self):
        """Restore real time methods."""
        if self.original_now:
            self.trading_engine._now = self.original_now
        if self.original_current_time:
            self.trading_engine._current_time = self.original_current_time

        log_debug("Restored trading engine time methods")

    async def _replay_loop(self, events: List[Dict[str, Any]]):
        """
        Main replay loop - processes events chronologically.

        Args:
            events: List of events sorted by timestamp
        """
        try:
            log_info(f"Starting replay loop with {len(events)} events")

            for i, event in enumerate(events):
                # Check if paused
                while self.status == "paused":
                    await asyncio.sleep(0.1)

                # Check if stopped
                if self.status == "stopped":
                    log_info("Replay stopped by user")
                    break

                # Update replay clock
                self.simulation_clock = event["timestamp"]

                # Process event based on type
                try:
                    if event["type"] == "alert":
                        await self._process_alert(event["data"])
                    elif event["type"] == "price":
                        await self._process_price_update(event["data"])
                    elif event["type"] == "level":
                        await self._process_level_update(event["data"])
                except Exception as e:
                    log_error(f"Error processing event {i}: {e}")

                # Update progress
                self.processed_events = i + 1
                await self._update_progress()

                # Broadcast current state to frontend
                await self._broadcast_state()

                # Calculate delay until next event (speed-adjusted)
                if i < len(events) - 1:
                    next_event = events[i + 1]
                    delay = self._calculate_delay(event["timestamp"], next_event["timestamp"])
                    await asyncio.sleep(delay)

            # Replay complete
            if self.status != "stopped":
                log_info("Replay completed successfully")
                await self._complete_session()

        except asyncio.CancelledError:
            log_info("Replay task cancelled")
            raise
        except Exception as e:
            log_error(f"Replay loop error: {e}")
            await self._error_session(str(e))
            raise
        finally:
            self._unpatch_time_methods()
            self.status = "stopped"

    async def _process_alert(self, alert_data: Dict[str, Any]):
        """
        Process a historical alert as if it just arrived.

        Args:
            alert_data: Alert data from database
        """
        log_debug(f"Processing alert: {alert_data.get('message', 'N/A')}")

        # Convert to format expected by trading engine
        alert = {
            "id": alert_data.get("id"),
            "ticker": alert_data.get("ticker"),
            "source": alert_data.get("source"),
            "message": alert_data.get("message"),
            "direction": alert_data.get("direction"),
            "confidence": alert_data.get("confidence"),
            "price": float(alert_data.get("price")) if alert_data.get("price") else None,
            "alert_type": alert_data.get("alert_type", "trade_alert"),
            "timestamp": self.simulation_clock.isoformat()
            if self.simulation_clock
            else None,  # Use replay clock, not historical
        }

        # Broadcast alert event to frontend (for timeline display)
        await self.broadcast(
            {
                "type": "simulation_alert_processed",
                "session_id": str(self.session_id),
                "timestamp": self.simulation_clock.isoformat() if self.simulation_clock else None,
                "alert": alert,
            }
        )

        # Play TTS audio if at 1x speed and TTS function is available
        if self.speed == 1.0 and self.tts_func and alert.get("message"):
            try:
                # Generate and broadcast TTS audio
                await self.tts_func(alert["message"])
            except Exception as e:
                log_error(f"Failed to generate TTS audio for replay alert: {e}")

        # Process through trading engine with historical context
        # Create a minimal context with just current_time for simulation
        historical_context = HistoricalTimeContext(current_time=self.simulation_clock)
        result = await self.trading_engine.process_trade_alert(
            alert, historical_context=historical_context
        )

        # If trade opened, mark it as replay and broadcast event
        if result.get("trade_id"):
            trade_id = UUID(result["trade_id"])
            await self.db.execute(
                """
                UPDATE trades
                SET simulator_session_id = $1, is_simulator = TRUE
                WHERE id = $2
            """,
                self.session_id,
                trade_id,
            )

            log_info(f"Replay trade opened: {result['trade_id']}")

            # Broadcast trade opened event
            trade = await self.db.fetchrow("SELECT * FROM trades WHERE id = $1", trade_id)
            await self.broadcast(
                {
                    "type": "simulation_trade_opened",
                    "session_id": str(self.session_id),
                    "timestamp": self.simulation_clock.isoformat()
                    if self.simulation_clock
                    else None,
                    "trade": dict(trade) if trade else None,
                }
            )

    async def _process_price_update(self, price_data: Dict[str, Any]):
        """
        Process a historical price update - check open trades.

        Args:
            price_data: Price data from database
        """
        ticker = price_data["ticker"]
        price = float(price_data["price"])

        # Check open replay trades for exits with historical context
        historical_context = HistoricalTimeContext(current_time=self.simulation_clock)
        closed = await self.trading_engine.check_open_trades(
            ticker, price, historical_context=historical_context
        )

        if closed:
            log_info(f"Closed {len(closed)} trades at ${price:.2f}")

            # Broadcast trade closed events
            for trade in closed:
                await self.broadcast(
                    {
                        "type": "simulation_trade_closed",
                        "session_id": str(self.session_id),
                        "timestamp": self.simulation_clock.isoformat()
                        if self.simulation_clock
                        else None,
                        "trade": {
                            "id": str(trade["id"]),
                            "option_type": trade.get("option_type"),
                            "strike": float(trade.get("strike")) if trade.get("strike") else None,
                            "entry_price": float(trade.get("entry_option_price"))
                            if trade.get("entry_option_price")
                            else None,
                            "exit_price": float(trade.get("exit_option_price"))
                            if trade.get("exit_option_price")
                            else None,
                            "exit_reason": trade.get("exit_reason"),
                            "pnl": float(trade.get("option_pnl_dollars"))
                            if trade.get("option_pnl_dollars")
                            else 0,
                            "pnl_pct": float(trade.get("option_pnl_pct"))
                            if trade.get("option_pnl_pct")
                            else 0,
                        },
                    }
                )

    async def _process_level_update(self, level_data: Dict[str, Any]):
        """
        Process a historical level update.

        Args:
            level_data: Level data from database
        """
        # Levels are informational - already in DB
        # Could broadcast to frontend for visualization if needed
        pass

    def _calculate_delay(self, current_time: datetime, next_time: datetime) -> float:
        """
        Calculate sleep time between events (speed-adjusted).

        Args:
            current_time: Current event timestamp
            next_time: Next event timestamp

        Returns:
            Sleep duration in seconds
        """
        real_delta = (next_time - current_time).total_seconds()
        adjusted_delta = real_delta / self.speed

        # Cap at minimum 10ms to avoid spamming
        # Cap at maximum 1s to keep UI responsive
        return max(0.01, min(1.0, adjusted_delta))

    async def _update_progress(self):
        """Update session progress in database."""
        if self.session_id:
            await self.db.execute(
                """
                UPDATE simulator_sessions
                SET current_simulation_time = $1,
                    total_events = $2,
                    processed_events = $3
                WHERE id = $4
            """,
                self.simulation_clock,
                self.total_events,
                self.processed_events,
                self.session_id,
            )

    async def _broadcast_state(self):
        """Broadcast current replay state to frontend via WebSocket."""
        try:
            # Get open positions and calculate session P&L
            positions = await self.trading_engine.get_open_trades()

            # Calculate session P&L from all replay trades
            session_pnl = (
                await self.db.fetchval(
                    """
                SELECT COALESCE(SUM(pnl_dollars), 0)
                FROM trades
                WHERE is_simulator = TRUE AND status = 'closed'
                AND created_at >= (
                    SELECT started_at FROM simulator_sessions WHERE id = $1
                )
            """,
                    self.session_id,
                )
                or 0
            )

            # Count trades
            trades_opened = (
                await self.db.fetchval(
                    """
                SELECT COUNT(*)
                FROM trades
                WHERE is_simulator = TRUE
                AND created_at >= (
                    SELECT started_at FROM simulator_sessions WHERE id = $1
                )
            """,
                    self.session_id,
                )
                or 0
            )

            trades_closed = (
                await self.db.fetchval(
                    """
                SELECT COUNT(*)
                FROM trades
                WHERE is_simulator = TRUE AND status = 'closed'
                AND created_at >= (
                    SELECT started_at FROM simulator_sessions WHERE id = $1
                )
            """,
                    self.session_id,
                )
                or 0
            )

            await self.broadcast(
                {
                    "type": "simulation_progress",
                    "session_id": str(self.session_id),
                    "current_time": self.simulation_clock.isoformat()
                    if self.simulation_clock
                    else None,
                    "speed": self.speed,
                    "status": self.status,
                    "progress": (self.processed_events / self.total_events)
                    if self.total_events > 0
                    else 0,
                    "open_trades": len(positions),
                    "session_pnl": float(session_pnl),
                    "trades_opened": trades_opened,
                    "trades_closed": trades_closed,
                }
            )
        except Exception as e:
            log_error(f"Error broadcasting replay state: {e}")

    async def _complete_session(self):
        """Mark session as completed and send summary."""
        if self.session_id:
            await self.db.execute(
                """
                UPDATE simulator_sessions
                SET status = 'completed', completed_at = NOW()
                WHERE id = $1
            """,
                self.session_id,
            )

        self.status = "stopped"

        # Calculate final summary
        summary = await self._calculate_summary()

        await self.broadcast(
            {"type": "simulation_stopped", "session_id": str(self.session_id), "summary": summary}
        )

        log_info(f"Simulator session completed: {self.session_id}")

    async def _error_session(self, error_message: str):
        """Mark session as errored."""
        if self.session_id:
            await self.db.execute(
                """
                UPDATE simulator_sessions
                SET status = 'error',
                    completed_at = NOW(),
                    error_message = $1
                WHERE id = $2
            """,
                error_message,
                self.session_id,
            )

        self.status = "stopped"

        await self.broadcast(
            {"type": "simulation_error", "session_id": str(self.session_id), "error": error_message}
        )

    # =========================================================================
    # Control Methods
    # =========================================================================

    async def _calculate_summary(self) -> dict:
        """Calculate summary statistics for completed session."""
        if not self.session_id:
            return {}

        # Get all closed trades from this session
        trades = await self.db.fetch(
            """
            SELECT *
            FROM trades
            WHERE is_simulator = TRUE AND status = 'closed'
            AND created_at >= (SELECT started_at FROM simulator_sessions WHERE id = $1)
            ORDER BY created_at
        """,
            self.session_id,
        )

        if not trades:
            return {
                "trades_opened": 0,
                "trades_closed": 0,
                "win_rate": 0,
                "total_pnl": 0,
                "avg_pnl": 0,
                "largest_win": 0,
                "largest_loss": 0,
                "duration_simulated": "0h 0m",
            }

        wins = [t for t in trades if t["pnl_dollars"] > 0]
        losses = [t for t in trades if t["pnl_dollars"] <= 0]

        total_pnl = sum(t["pnl_dollars"] for t in trades)
        win_rate = len(wins) / len(trades) if trades else 0

        largest_win = max((t["pnl_dollars"] for t in wins), default=0)
        largest_loss = min((t["pnl_dollars"] for t in losses), default=0)

        # Calculate duration
        session = await self.db.fetchrow(
            "SELECT start_time, end_time FROM simulator_sessions WHERE id = $1", self.session_id
        )
        if session:
            duration = session["end_time"] - session["start_time"]
            hours = int(duration.total_seconds() // 3600)
            minutes = int((duration.total_seconds() % 3600) // 60)
            duration_str = f"{hours}h {minutes}m"
        else:
            duration_str = "Unknown"

        return {
            "trades_opened": len(trades),
            "trades_closed": len(trades),
            "win_rate": win_rate,
            "total_pnl": float(total_pnl),
            "avg_pnl": float(total_pnl / len(trades)) if trades else 0,
            "largest_win": float(largest_win),
            "largest_loss": float(largest_loss),
            "duration_simulated": duration_str,
        }

    async def pause(self):
        """Pause replay."""
        if self.status != "running":
            raise RuntimeError("Cannot pause - simulator not running")

        self.status = "paused"

        if self.session_id:
            await self.db.execute(
                """
                UPDATE simulator_sessions SET status = 'paused' WHERE id = $1
            """,
                self.session_id,
            )

        await self.broadcast({"type": "simulation_paused", "session_id": str(self.session_id)})

        log_info("Simulator paused")

        await self.broadcast({"type": "simulation_paused", "session_id": str(self.session_id)})

    async def resume(self):
        """Resume replay."""
        if self.status != "paused":
            raise RuntimeError("Cannot resume - replay not paused")

        self.status = "running"

        if self.session_id:
            await self.db.execute(
                """
                UPDATE simulator_sessions SET status = 'running' WHERE id = $1
            """,
                self.session_id,
            )

        log_info("Replay resumed")

        await self.broadcast({"type": "simulation_resumed", "session_id": str(self.session_id)})

    async def stop(self):
        """Stop replay and restore real time."""
        if self.status == "stopped":
            return

        self.status = "stopped"

        # Cancel replay task
        if self.task and not self.task.done():
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass

        # Restore time methods
        self._unpatch_time_methods()

        # Calculate summary and update session
        summary = await self._calculate_summary()

        if self.session_id:
            await self.db.execute(
                """
                UPDATE simulator_sessions
                SET status = 'stopped', completed_at = NOW()
                WHERE id = $1
            """,
                self.session_id,
            )

        await self.broadcast(
            {"type": "simulation_stopped", "session_id": str(self.session_id), "summary": summary}
        )

        log_info("Simulator stopped")

        await self.broadcast({"type": "simulation_stopped", "session_id": str(self.session_id)})

        # Clear state
        self.session_id = None
        self.simulation_clock = None

    async def set_speed(self, speed: float):
        """
        Change playback speed.

        Args:
            speed: New speed multiplier (0.1 to 10.0)
        """
        speed = max(0.1, min(10.0, speed))
        self.speed = speed

        if self.session_id:
            await self.db.execute(
                """
                UPDATE simulator_sessions SET speed = $1 WHERE id = $2
            """,
                Decimal(str(speed)),
                self.session_id,
            )

        log_info(f"Replay speed changed to {speed}x")

        await self.broadcast(
            {"type": "simulation_speed_changed", "session_id": str(self.session_id), "speed": speed}
        )

    def get_status(self) -> Dict[str, Any]:
        """
        Get current replay status.

        Returns:
            Status dict with session info
        """
        if self.status == "stopped" or not self.session_id:
            return {"active": False, "replay_mode": False}

        return {
            "active": True,
            "replay_mode": True,
            "session_id": str(self.session_id),
            "simulation_time": self.simulation_clock.isoformat() if self.simulation_clock else None,
            "speed": self.speed,
            "status": self.status,
            "progress": {
                "total": self.total_events,
                "processed": self.processed_events,
                "percent": round(
                    (self.processed_events / self.total_events * 100)
                    if self.total_events > 0
                    else 0,
                    1,
                ),
            },
        }
