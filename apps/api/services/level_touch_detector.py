"""
Level Touch Detector Service

Detects when price touches key levels (PrevHigh, PrevLow, etc.) and generates
internal HLS trade alerts for the level reversal strategy.

This service acts as an ALERT SOURCE - it generates trade alerts that flow through
the existing alert pipeline (qualification, trade decision, etc.).

Detection is ALWAYS-ON: alerts are generated and stored regardless of whether HLS
is enabled in the trading profile. Trade gating happens downstream in
AlertQualifierSubscriber (disabled HLS → alerts shown as "Ignored" in UI).

For backfill, use publish_event=False to store alerts without triggering live
qualification/trading.

The exit behavior comes from the trading profile's exit settings, NOT from this service.

Usage:
    from services.level_touch_detector import LevelTouchDetector

    detector = LevelTouchDetector(
        db_pool=db_pool,
        ticker="MES",
        config=LevelTouchConfig(
            enabled=True,
            levels=["prior_rth_high", "prior_rth_low", "settlement"],
        ),
    )

    # Called on each price update
    await detector.handle_price_update(ticker, price, timestamp)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import TYPE_CHECKING, Optional, Literal, Set

from constants.market import PT_TZ

if TYPE_CHECKING:
    import asyncpg
    from context.time import TimeContext

from repositories import Repositories
from schemas.alerts import TradeAlertRequest
from services.alerts import TradeAlertService
from utils.logger import log_debug, log_info


@dataclass
class LevelTouchConfig:
    """Configuration for level touch detection."""

    enabled: bool = False
    levels: list[str] = field(
        default_factory=lambda: [
            "prior_rth_high",
            "prior_rth_low",
            "on_high",
            "on_low",
            "settlement",
        ]
    )
    min_travel_points: float = 20.0  # Price must travel this far toward level from open
    touch_threshold_points: float = 0.5  # Within this many points counts as "touch"


@dataclass
class SessionState:
    """Tracks state for the current trading session."""

    date: date
    session_open_price: Optional[float] = None
    touched_levels: Set[str] = field(default_factory=set)  # Levels already touched today
    level_prices: dict[str, float] = field(default_factory=dict)  # Cached level prices
    level_display_names: dict[str, str] = field(default_factory=dict)  # name → display name


class LevelTouchDetector:
    """
    Detects level touches and generates internal trade alerts.

    Subscribes to price updates and checks if price has touched any watched levels.
    Generates trade alerts that flow through the existing qualification pipeline.

    The travel filter ensures we only alert on levels that price has meaningfully
    approached - not levels it opened near.
    """

    def __init__(
        self,
        db_pool: "asyncpg.Pool",
        ticker: str,
        config: Optional[LevelTouchConfig] = None,
        publish_event: bool = True,
    ):
        """
        Initialize level touch detector.

        Args:
            db_pool: Database connection pool
            ticker: Ticker to monitor (e.g., "SPX")
            config: Level touch configuration (defaults to LevelTouchConfig())
            publish_event: Whether to publish TradeAlertStoredEvent on alert creation.
                          Set to False for backfill (store alerts without triggering
                          live qualification/trading).
        """
        self.db = db_pool
        self.ticker = ticker
        self.config = config or LevelTouchConfig()
        self._publish_event = publish_event
        self.repos = Repositories(db_pool)
        self.alert_service = TradeAlertService(db_pool)
        self.tz = PT_TZ
        self._session: Optional[SessionState] = None

    async def handle_price_update(
        self,
        ticker: str,
        price: float,
        timestamp: datetime,
        time_context: Optional["TimeContext"] = None,
    ) -> Optional[str]:
        """
        Handle a price update and check for level touches.

        Args:
            ticker: Ticker symbol
            price: Current price
            timestamp: Price timestamp
            time_context: Optional TimeContext for backtesting

        Returns:
            Level name that was touched, or None if no touch
        """
        if not self.config.enabled:
            return None

        if ticker != self.ticker:
            return None

        # Get current date in PT
        current_date = timestamp.astimezone(self.tz).date()

        # Initialize or reset session if new day
        if self._session is None or self._session.date != current_date:
            await self._init_session(current_date, price, timestamp)

        assert self._session is not None

        # If we don't have session open price, set it now
        if self._session.session_open_price is None:
            self._session.session_open_price = price
            log_info(f"Session open price set: {price:.2f}")
            return None

        # Check each configured level
        for level_name in self.config.levels:
            level_price = self._session.level_prices.get(level_name)
            if level_price is None:
                continue

            # Skip if already touched today
            if level_name in self._session.touched_levels:
                continue

            # Check if this is a valid touch
            touch_result = self._check_level_touch(
                level_name=level_name,
                level_price=level_price,
                current_price=price,
                session_open=self._session.session_open_price,
            )

            if touch_result is not None:
                # Mark as touched to prevent duplicate alerts
                self._session.touched_levels.add(level_name)

                # Generate trade alert
                direction = touch_result
                await self._generate_alert(
                    level_name=level_name,
                    level_price=level_price,
                    direction=direction,
                    touch_price=price,
                    timestamp=timestamp,
                    time_context=time_context,
                )
                return level_name

        return None

    def _check_level_touch(
        self,
        level_name: str,
        level_price: float,
        current_price: float,
        session_open: float,
    ) -> Optional[Literal["bullish", "bearish"]]:
        """
        Check if current price touches a level with valid travel.

        Args:
            level_name: Name of the level
            level_price: Price of the level
            current_price: Current market price
            session_open: Session open price

        Returns:
            Direction for trade (bullish/bearish) if valid touch, None otherwise
        """
        # Check if we're within touch threshold
        distance = abs(current_price - level_price)
        if distance > self.config.touch_threshold_points:
            return None

        # Determine level type (resistance or support)
        name_lower = level_name.lower()
        is_high_level = "high" in name_lower
        is_low_level = "low" in name_lower

        if is_high_level:
            # For resistance levels (highs): need to have traveled UP from open
            travel = level_price - session_open
            if travel < self.config.min_travel_points:
                log_debug(
                    f"Insufficient travel to {level_name} @ {level_price:.2f}: "
                    f"{travel:.1f} pts (need {self.config.min_travel_points}), "
                    f"session_open={session_open:.2f}, price={current_price:.2f}"
                )
                return None
            # Touch of resistance = bearish reversal
            return "bearish"

        elif is_low_level:
            # For support levels (lows): need to have traveled DOWN from open
            travel = session_open - level_price
            if travel < self.config.min_travel_points:
                log_debug(
                    f"Insufficient travel to {level_name} @ {level_price:.2f}: "
                    f"{travel:.1f} pts (need {self.config.min_travel_points}), "
                    f"session_open={session_open:.2f}, price={current_price:.2f}"
                )
                return None
            # Touch of support = bullish reversal
            return "bullish"

        else:
            # Neutral level (e.g., settlement): determine direction by approach side
            # If price traveled UP to reach the level → resistance → bearish
            # If price traveled DOWN to reach the level → support → bullish
            if current_price >= session_open:
                # Approached from below (traveled up)
                travel = level_price - session_open
                if travel < self.config.min_travel_points:
                    log_debug(
                        f"Insufficient travel to {level_name} @ {level_price:.2f}: "
                        f"{travel:.1f} pts (need {self.config.min_travel_points}), "
                        f"session_open={session_open:.2f}, price={current_price:.2f}"
                    )
                    return None
                return "bearish"
            else:
                # Approached from above (traveled down)
                travel = session_open - level_price
                if travel < self.config.min_travel_points:
                    log_debug(
                        f"Insufficient travel to {level_name} @ {level_price:.2f}: "
                        f"{travel:.1f} pts (need {self.config.min_travel_points}), "
                        f"session_open={session_open:.2f}, price={current_price:.2f}"
                    )
                    return None
                return "bullish"

    async def _generate_alert(
        self,
        level_name: str,
        level_price: float,
        direction: Literal["bullish", "bearish"],
        touch_price: float,
        timestamp: datetime,
        time_context: Optional["TimeContext"] = None,
    ) -> None:
        """
        Generate an internal trade alert for a level touch.

        Args:
            level_name: Name of the level touched
            level_price: Price of the level
            direction: Trade direction (bullish/bearish)
            touch_price: Price at which the touch occurred
            timestamp: Timestamp of the touch
            time_context: Optional TimeContext for backtesting
        """
        # Create alert message in same format as TradingView alerts
        # Use display name for human-readable messages (parser extracts via regex)
        assert self._session is not None
        display_name = self._session.level_display_names.get(level_name, level_name)
        message = f"HLS|{self.ticker}|{direction}|{display_name} touch at {touch_price:.2f}"

        alert_input = TradeAlertRequest(
            ticker=self.ticker,
            source="HLS",  # Prior RTH High/Low Scalp source
            direction=direction,
            price=touch_price,
            message=message,
            icons="HLS",
            timestamp=timestamp,
        )

        log_info(
            f"Level touch detected: {level_name} @ {level_price:.2f}, "
            f"touch price {touch_price:.2f}, direction {direction}"
        )

        # Store alert (and optionally publish event for live pipeline)
        await self.alert_service.store_trade_alert(
            alert=alert_input,
            publish_event=self._publish_event,
            time_context=time_context,
        )

    async def _init_session(
        self, current_date: date, current_price: float, timestamp: datetime
    ) -> None:
        """
        Initialize session state for a new trading day.

        Args:
            current_date: Date to initialize for
            current_price: Current price (may become session open)
            timestamp: Current timestamp
        """
        self._session = SessionState(
            date=current_date,
            session_open_price=None,  # Will be set on first price update
            touched_levels=set(),
            level_prices={},
            level_display_names={},
        )

        # Load level prices for today
        levels = await self.repos.levels.get_current_levels(self.ticker, current_date)
        for level in levels:
            level_name = level.get("name")
            level_price = level.get("price")
            if level_name in self.config.levels and level_price is not None:
                self._session.level_prices[level_name] = float(level_price)
                display_name = level.get("display_name") or level_name
                self._session.level_display_names[level_name] = display_name
                log_debug(f"Loaded level {level_name} ({display_name}): {level_price:.2f}")

        log_info(
            f"Initialized session for {current_date}: "
            f"watching {len(self._session.level_prices)} levels: "
            f"{self._session.level_prices}"
        )

    def reset(self) -> None:
        """Reset session state. Call at start of new day."""
        self._session = None
