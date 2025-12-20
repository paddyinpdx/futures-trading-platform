"""
Replay Engine for Keryx

Replays historical trading data as if happening in real-time.
Useful for testing, validation, and strategy optimization.
"""

import asyncio
import logging
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4
from typing import Optional, Callable, List, Dict, Any

import asyncpg
from logger import log_info, log_debug, log_error, log_warning


class ReplayEngine:
    """
    Replays historical trading sessions by processing stored events chronologically.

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
        broadcast_func: Callable
    ):
        """
        Initialize replay engine.

        Args:
            db_pool: Database connection pool
            trading_engine: TradingEngine instance to control
            broadcast_func: Async function to broadcast WebSocket messages
        """
        self.db = db_pool
        self.trading_engine = trading_engine
        self.broadcast = broadcast_func

        # Replay state
        self.session_id: Optional[UUID] = None
        self.replay_clock: Optional[datetime] = None
        self.speed: float = 1.0
        self.status: str = 'stopped'  # running, paused, stopped
        self.task: Optional[asyncio.Task] = None

        # Original time methods (for restoring)
        self.original_now: Optional[Callable] = None
        self.original_current_time: Optional[Callable] = None

        # Progress tracking
        self.total_events: int = 0
        self.processed_events: int = 0

        log_info("ReplayEngine initialized")

    async def start_replay(
        self,
        start_time: datetime,
        end_time: datetime,
        speed: float = 1.0
    ) -> UUID:
        """
        Start a new replay session.

        Args:
            start_time: Start of replay period
            end_time: End of replay period
            speed: Playback speed multiplier (0.1 to 10.0)

        Returns:
            Session UUID
        """
        if self.status == 'running':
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

        # Load all events for time range
        log_info(f"Loading events from {start_time} to {end_time}...")
        events = await self._load_events(start_time, end_time)
        self.total_events = len(events)
        self.processed_events = 0

        log_info(f"Loaded {self.total_events} events for replay")

        # Patch trading engine's time methods
        self._patch_time_methods()

        # Set initial replay clock
        self.replay_clock = start_time
        self.status = 'running'

        # Start replay loop in background
        self.task = asyncio.create_task(self._replay_loop(events))

        log_info(f"Replay started: session={self.session_id}, speed={speed}x")

        return self.session_id

    async def _create_session(
        self,
        start_time: datetime,
        end_time: datetime,
        speed: float
    ) -> UUID:
        """Create a new replay session in database."""
        session_id = uuid4()

        await self.db.execute("""
            INSERT INTO replay_sessions (
                id, start_time, end_time, speed, status, current_replay_time
            )
            VALUES ($1, $2, $3, $4, $5, $6)
        """,
            session_id,
            start_time,
            end_time,
            Decimal(str(speed)),
            'running',
            start_time
        )

        return session_id

    async def _clear_replay_trades(self):
        """Clear any open replay trades from previous sessions."""
        await self.db.execute("""
            DELETE FROM trades WHERE is_replay = TRUE AND status = 'open'
        """)

    async def _load_events(
        self,
        start_time: datetime,
        end_time: datetime
    ) -> List[Dict[str, Any]]:
        """
        Load all events (alerts, prices, levels) sorted chronologically.

        Returns:
            List of events sorted by timestamp
        """
        events = []

        # Load alerts
        alerts = await self.db.fetch("""
            SELECT
                timestamp,
                'alert' as event_type,
                id,
                ticker,
                source,
                message,
                direction,
                confidence,
                price,
                alert_type
            FROM alerts
            WHERE timestamp BETWEEN $1 AND $2
            ORDER BY timestamp
        """, start_time, end_time)

        for alert in alerts:
            events.append({
                'timestamp': alert['timestamp'],
                'type': 'alert',
                'data': dict(alert)
            })

        log_debug(f"Loaded {len(alerts)} alerts")

        # Load price snapshots
        prices = await self.db.fetch("""
            SELECT
                timestamp,
                'price' as event_type,
                ticker,
                price,
                source
            FROM price_snapshots
            WHERE timestamp BETWEEN $1 AND $2
            ORDER BY timestamp
        """, start_time, end_time)

        for price in prices:
            events.append({
                'timestamp': price['timestamp'],
                'type': 'price',
                'data': dict(price)
            })

        log_debug(f"Loaded {len(prices)} price snapshots")

        # Load level updates
        levels = await self.db.fetch("""
            SELECT
                timestamp,
                'level' as event_type,
                ticker,
                name,
                price,
                source,
                display_name
            FROM levels
            WHERE timestamp BETWEEN $1 AND $2
            ORDER BY timestamp
        """, start_time, end_time)

        for level in levels:
            events.append({
                'timestamp': level['timestamp'],
                'type': 'level',
                'data': dict(level)
            })

        log_debug(f"Loaded {len(levels)} level updates")

        # Sort all events chronologically
        events.sort(key=lambda e: e['timestamp'])

        return events

    def _patch_time_methods(self):
        """Override trading engine's time to use replay clock."""
        self.original_now = self.trading_engine._now
        self.original_current_time = self.trading_engine._current_time

        # Replace with replay time
        self.trading_engine._now = lambda: self.replay_clock
        self.trading_engine._current_time = lambda: self.replay_clock.time()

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
                while self.status == 'paused':
                    await asyncio.sleep(0.1)

                # Check if stopped
                if self.status == 'stopped':
                    log_info("Replay stopped by user")
                    break

                # Update replay clock
                self.replay_clock = event['timestamp']

                # Process event based on type
                try:
                    if event['type'] == 'alert':
                        await self._process_alert(event['data'])
                    elif event['type'] == 'price':
                        await self._process_price_update(event['data'])
                    elif event['type'] == 'level':
                        await self._process_level_update(event['data'])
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
                    delay = self._calculate_delay(
                        event['timestamp'],
                        next_event['timestamp']
                    )
                    await asyncio.sleep(delay)

            # Replay complete
            if self.status != 'stopped':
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
            self.status = 'stopped'

    async def _process_alert(self, alert_data: Dict[str, Any]):
        """
        Process a historical alert as if it just arrived.

        Args:
            alert_data: Alert data from database
        """
        log_debug(f"Processing alert: {alert_data.get('message', 'N/A')}")

        # Convert to format expected by trading engine
        alert = {
            'ticker': alert_data.get('ticker'),
            'source': alert_data.get('source'),
            'message': alert_data.get('message'),
            'direction': alert_data.get('direction'),
            'confidence': alert_data.get('confidence'),
            'price': float(alert_data.get('price')) if alert_data.get('price') else None,
            'alert_type': alert_data.get('alert_type', 'signal')
        }

        # Process through trading engine
        result = await self.trading_engine.process_signal(alert)

        # If trade opened, mark it as replay
        if result.get('trade_id'):
            trade_id = UUID(result['trade_id'])
            await self.db.execute("""
                UPDATE trades
                SET replay_session_id = $1, is_replay = TRUE
                WHERE id = $2
            """, self.session_id, trade_id)

            log_info(f"Replay trade opened: {result['trade_id']}")

    async def _process_price_update(self, price_data: Dict[str, Any]):
        """
        Process a historical price update - check open trades.

        Args:
            price_data: Price data from database
        """
        ticker = price_data['ticker']
        price = float(price_data['price'])

        # Check open replay trades for exits
        closed = await self.trading_engine.check_open_trades(ticker, price)

        if closed:
            log_info(f"Closed {len(closed)} trades at ${price:.2f}")

    async def _process_level_update(self, level_data: Dict[str, Any]):
        """
        Process a historical level update.

        Args:
            level_data: Level data from database
        """
        # Levels are informational - already in DB
        # Could broadcast to frontend for visualization if needed
        pass

    def _calculate_delay(
        self,
        current_time: datetime,
        next_time: datetime
    ) -> float:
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
            await self.db.execute("""
                UPDATE replay_sessions
                SET current_replay_time = $1,
                    total_events = $2,
                    processed_events = $3
                WHERE id = $4
            """,
                self.replay_clock,
                self.total_events,
                self.processed_events,
                self.session_id
            )

    async def _broadcast_state(self):
        """Broadcast current replay state to frontend via WebSocket."""
        try:
            # Get open positions
            positions = await self.trading_engine.get_open_trades()

            await self.broadcast({
                'type': 'replay_update',
                'session_id': str(self.session_id),
                'replay_time': self.replay_clock.isoformat() if self.replay_clock else None,
                'speed': self.speed,
                'status': self.status,
                'progress': {
                    'total': self.total_events,
                    'processed': self.processed_events,
                    'percent': round((self.processed_events / self.total_events * 100) if self.total_events > 0 else 0, 1)
                },
                'positions': [dict(p) for p in positions]
            })
        except Exception as e:
            log_error(f"Error broadcasting replay state: {e}")

    async def _complete_session(self):
        """Mark session as completed."""
        if self.session_id:
            await self.db.execute("""
                UPDATE replay_sessions
                SET status = 'completed', completed_at = NOW()
                WHERE id = $1
            """, self.session_id)

        self.status = 'stopped'

        await self.broadcast({
            'type': 'replay_complete',
            'session_id': str(self.session_id)
        })

        log_info(f"Replay session completed: {self.session_id}")

    async def _error_session(self, error_message: str):
        """Mark session as errored."""
        if self.session_id:
            await self.db.execute("""
                UPDATE replay_sessions
                SET status = 'error',
                    completed_at = NOW(),
                    error_message = $1
                WHERE id = $2
            """, error_message, self.session_id)

        self.status = 'stopped'

        await self.broadcast({
            'type': 'replay_error',
            'session_id': str(self.session_id),
            'error': error_message
        })

    # =========================================================================
    # Control Methods
    # =========================================================================

    async def pause(self):
        """Pause replay."""
        if self.status != 'running':
            raise RuntimeError("Cannot pause - replay not running")

        self.status = 'paused'

        if self.session_id:
            await self.db.execute("""
                UPDATE replay_sessions SET status = 'paused' WHERE id = $1
            """, self.session_id)

        log_info("Replay paused")

        await self.broadcast({
            'type': 'replay_paused',
            'session_id': str(self.session_id)
        })

    async def resume(self):
        """Resume replay."""
        if self.status != 'paused':
            raise RuntimeError("Cannot resume - replay not paused")

        self.status = 'running'

        if self.session_id:
            await self.db.execute("""
                UPDATE replay_sessions SET status = 'running' WHERE id = $1
            """, self.session_id)

        log_info("Replay resumed")

        await self.broadcast({
            'type': 'replay_resumed',
            'session_id': str(self.session_id)
        })

    async def stop(self):
        """Stop replay and restore real time."""
        if self.status == 'stopped':
            return

        self.status = 'stopped'

        # Cancel replay task
        if self.task and not self.task.done():
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass

        # Restore time methods
        self._unpatch_time_methods()

        # Update session
        if self.session_id:
            await self.db.execute("""
                UPDATE replay_sessions
                SET status = 'stopped', completed_at = NOW()
                WHERE id = $1
            """, self.session_id)

        log_info("Replay stopped")

        await self.broadcast({
            'type': 'replay_stopped',
            'session_id': str(self.session_id)
        })

        # Clear state
        self.session_id = None
        self.replay_clock = None

    async def set_speed(self, speed: float):
        """
        Change playback speed.

        Args:
            speed: New speed multiplier (0.1 to 10.0)
        """
        speed = max(0.1, min(10.0, speed))
        self.speed = speed

        if self.session_id:
            await self.db.execute("""
                UPDATE replay_sessions SET speed = $1 WHERE id = $2
            """, Decimal(str(speed)), self.session_id)

        log_info(f"Replay speed changed to {speed}x")

        await self.broadcast({
            'type': 'replay_speed_changed',
            'session_id': str(self.session_id),
            'speed': speed
        })

    def get_status(self) -> Dict[str, Any]:
        """
        Get current replay status.

        Returns:
            Status dict with session info
        """
        if self.status == 'stopped' or not self.session_id:
            return {'active': False}

        return {
            'active': True,
            'session_id': str(self.session_id),
            'replay_time': self.replay_clock.isoformat() if self.replay_clock else None,
            'speed': self.speed,
            'status': self.status,
            'progress': {
                'total': self.total_events,
                'processed': self.processed_events,
                'percent': round((self.processed_events / self.total_events * 100) if self.total_events > 0 else 0, 1)
            }
        }
