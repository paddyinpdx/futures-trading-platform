"""
Unified Price Service - Single source of truth for all price operations.

start_polling(): Fetches fresh from IBKR every PRICE_POLLING_INTERVAL_SECONDS
(no cache/DB fallback). Prices are buffered in memory and batch-written to DB.

When a price update arrives (from polling or webhook), triggers downstream events:
- Broadcast to WebSocket clients
- Trigger trade monitoring
- Buffer for batch DB write

This service provides identical behavior for live trading and backtesting.
"""

import asyncio
from datetime import date, datetime, tzinfo
from typing import TYPE_CHECKING, Callable, Optional

import pytz

from constants.market import PT_TZ
from domain.types import (
    PriceTimestampRow,
    PriceUpdateResultDict,
)

if TYPE_CHECKING:
    import asyncpg

    from brokers.ibkr.client import IBKRClient

from repositories.prices import PriceRepository
from utils.instruments import is_market_open
from utils.logger import log_debug, log_error, log_info, log_warning

# Polling interval in seconds (1s with IBKR; prices batch-written to DB)
PRICE_POLLING_INTERVAL_SECONDS = 1

# How often to flush buffered prices to the database (seconds)
PRICE_DB_FLUSH_INTERVAL_SECONDS = 60

# DB storage granularity: keep one price per ticker per N-second bucket
PRICE_DB_STORAGE_INTERVAL_SECONDS = 5

# Tickers to poll for prices (IBKR supports MES/MNQ)
PRICE_POLLING_TICKERS = ["MES", "MNQ"]

# Market data recovery: resubscribe after this many consecutive null readings.
# At 1s polling interval, 30 = 30 seconds of no data before recovery attempt.
PRICE_MISSING_RESUBSCRIBE_THRESHOLD = 30


class PriceService:
    """
    Unified price service for all price operations.

    Provides:
    - start_polling(): Poll IBKR for live prices
    - on_price_update(): Handle price update events
    - get_historical_prices(): Get historical prices for backtesting
    """

    def __init__(
        self,
        get_db_pool: Optional[Callable[[], "asyncpg.Pool[asyncpg.Record]"]] = None,
        get_ibkr_client: Optional[Callable[[], Optional["IBKRClient"]]] = None,
    ):
        self.get_db_pool = get_db_pool
        self.get_ibkr_client = get_ibkr_client
        self._polling_task: Optional[asyncio.Task[None]] = None
        self._flush_task: Optional[asyncio.Task[None]] = None
        # Buffer: list of (ticker, price, source, timestamp, cumulative_volume) tuples
        self._price_buffer: list[tuple[str, float, str, datetime, Optional[int]]] = []
        # Latest price per ticker — updated on every poll tick for instant lookups.
        # Shared with DbPriceProvider so alert qualification can check memory
        # before falling back to DB (avoids 60s flush-interval gaps).
        self.latest_prices: dict[str, tuple[float, datetime]] = {}
        # Market data recovery: consecutive null readings per ticker
        self._consecutive_missing: dict[str, int] = {}
        # Track which dates we've already upserted daily closes for
        self._daily_close_written: set[tuple[str, date]] = set()

    async def start_polling(self) -> None:
        """
        Start the price polling loop and DB flush loop.

        Polls PRICE_POLLING_TICKERS every PRICE_POLLING_INTERVAL_SECONDS during market hours.
        Reads prices from IBKR's cached Ticker objects (updated in background by ib_async).
        Buffers prices in memory and batch-writes to DB every PRICE_DB_FLUSH_INTERVAL_SECONDS.
        Broadcasts to WebSocket and triggers trade monitoring on every tick.
        """
        log_info(
            f"Price polling started (interval={PRICE_POLLING_INTERVAL_SECONDS}s, "
            f"flush_interval={PRICE_DB_FLUSH_INTERVAL_SECONDS}s, "
            f"tickers={PRICE_POLLING_TICKERS})"
        )

        # Start the DB flush loop as a concurrent task
        self._flush_task = asyncio.create_task(self._flush_loop())

        first_run = True

        try:
            while True:
                # Sleep first (except on first run to get prices immediately)
                if not first_run:
                    await asyncio.sleep(PRICE_POLLING_INTERVAL_SECONDS)
                first_run = False

                for ticker in PRICE_POLLING_TICKERS:
                    try:
                        # Skip if outside market hours for this ticker.
                        # Futures use extended hours (full Globex session) so prices
                        # display in the header whenever the market is actually open.
                        if not is_market_open(ticker, allow_extended_hours=True):
                            continue

                        # Read from IBKR's cached Ticker (non-blocking)
                        price = self._get_ibkr_price(ticker)

                        if price is not None:
                            # Read cumulative volume alongside price
                            cum_vol = self._get_ibkr_volume(ticker)
                            now_utc = datetime.now(pytz.UTC)
                            # Buffer for batch DB write
                            self._price_buffer.append((ticker, price, "IBKR", now_utc, cum_vol))
                            # Update latest price for instant lookups
                            self.latest_prices[ticker] = (price, now_utc)
                            # Broadcast + trade monitoring (no DB write)
                            await self.on_price_update(ticker, price, "IBKR")
                            # Reset missing counter on successful read
                            self._consecutive_missing[ticker] = 0
                        else:
                            log_debug(f"No IBKR price available for {ticker}")
                            await self._check_resubscribe(ticker)

                    except Exception as e:  # noqa: BLE001 - IBKR price read failure
                        log_error(f"IBKR price fetch failed for {ticker}: {e}")
        finally:
            # Flush remaining buffered prices on shutdown
            await self._flush_prices()
            if self._flush_task:
                self._flush_task.cancel()

    async def on_price_update(
        self,
        ticker: str,
        price: float,
        source: str,
    ) -> PriceUpdateResultDict:
        """
        Handle price update - publishes PriceUpdatedEvent (no DB write).

        DB writes are handled by the batch flush loop. All downstream logic
        (WebSocket broadcast, trade monitoring, P&L snapshots) is handled by
        event subscribers.

        Args:
            ticker: Ticker symbol
            price: Current price
            source: Price source (e.g., "IBKR", "DATABENTO")

        Returns:
            Dict with processing results
        """
        from services.price_processor import process_price_update

        return await process_price_update(
            ticker=ticker,
            price=price,
            source=source,
        )

    async def get_historical_prices(
        self,
        ticker: str,
        target_date: date,
    ) -> list[PriceTimestampRow]:
        """
        Get historical prices for backtesting.

        Loads from database (primary source for historical data).

        Args:
            ticker: Ticker symbol (e.g., "SPX")
            target_date: Date to fetch prices for

        Returns:
            List of price dicts: [{"timestamp": datetime, "price": float}, ...]
        """
        tz = PT_TZ

        prices = await self._get_db_historical_prices(ticker, target_date, tz)
        if prices:
            log_debug(f"Loaded {len(prices)} historical prices for {ticker} from DB")
            return prices

        log_warning(f"No historical prices available for {ticker} on {target_date}")
        return []

    # =========================================================================
    # Batch DB write
    # =========================================================================

    async def _flush_loop(self) -> None:
        """Background task that periodically flushes buffered prices to DB."""
        try:
            while True:
                await asyncio.sleep(PRICE_DB_FLUSH_INTERVAL_SECONDS)
                await self._flush_prices()
        except asyncio.CancelledError:
            pass

    async def _flush_prices(self) -> None:
        """Flush buffered prices to DB using batch insert.

        Downsamples to PRICE_DB_STORAGE_INTERVAL_SECONDS before writing:
        keeps the latest price per ticker in each N-second bucket.
        """
        if not self._price_buffer:
            return

        db_pool = self.get_db_pool() if self.get_db_pool is not None else None
        if not db_pool:
            log_error("Cannot flush prices: db_pool is None")
            return

        # Swap buffer so new prices accumulate in a fresh list during flush
        to_flush = self._price_buffer
        self._price_buffer = []

        # Downsample: keep latest price per (ticker, 5s-bucket)
        to_flush = self._downsample_prices(to_flush)

        try:
            # Resolve contract tickers from IBKR client for storage
            contract_tickers: dict[str, str] = {}
            ibkr = self._get_ibkr_client_instance()
            if ibkr:
                for ticker in PRICE_POLLING_TICKERS:
                    ct = ibkr.get_contract_ticker(ticker)
                    if ct:
                        contract_tickers[ticker] = ct

            price_repo = PriceRepository(db_pool)
            inserted = await price_repo.insert_prices_batch(to_flush, contract_tickers)
            log_debug(f"Flushed {inserted}/{len(to_flush)} prices to DB")
        except Exception as e:  # noqa: BLE001 - DB flush failure
            log_error(f"Failed to flush prices to DB: {e}")

        # Upsert daily close after market close (keeps daily_closes table current)
        await self._maybe_upsert_daily_close(db_pool)

    async def _maybe_upsert_daily_close(
        self,
        db_pool: "asyncpg.Pool[asyncpg.Record]",
    ) -> None:
        """Upsert today's daily close into daily_closes table after 4 PM ET.

        Called from _flush_prices. Checks each ticker in latest_prices.
        Only runs once per (ticker, date) to avoid repeated queries.
        """
        now_et = datetime.now(pytz.timezone("US/Eastern"))
        if now_et.hour < 16:
            return

        today = now_et.date()
        for ticker, (price, _ts) in self.latest_prices.items():
            key = (ticker, today)
            if key in self._daily_close_written:
                continue
            try:
                price_repo = PriceRepository(db_pool)
                await price_repo.upsert_daily_close(ticker, today, price)
                self._daily_close_written.add(key)
                log_debug(f"Upserted daily close for {ticker} on {today}: {price}")
            except Exception as e:  # noqa: BLE001 - daily close upsert failure
                log_error(f"Failed to upsert daily close for {ticker}: {e}")

    @staticmethod
    def _downsample_prices(
        prices: list[tuple[str, float, str, datetime, Optional[int]]],
    ) -> list[tuple[str, float, str, datetime, Optional[int]]]:
        """Keep only the latest price per ticker per PRICE_DB_STORAGE_INTERVAL_SECONDS bucket.

        Converts cumulative IBKR volume to per-interval delta volume by diffing
        consecutive bucket values per ticker. This produces per-bar volume
        consistent with Databento's per-bar volume.
        """
        # Key: (ticker, bucket_epoch) → (ticker, price, source, timestamp, cum_vol)
        buckets: dict[tuple[str, int], tuple[str, float, str, datetime, Optional[int]]] = {}
        interval = PRICE_DB_STORAGE_INTERVAL_SECONDS
        for entry in prices:
            ticker, _price, _source, ts, _cum_vol = entry
            bucket = int(ts.timestamp()) // interval
            key = (ticker, bucket)
            # Later entries overwrite earlier ones → keeps latest per bucket
            buckets[key] = entry

        # Sort by (ticker, bucket) to compute delta volume
        sorted_keys = sorted(buckets.keys())

        result: list[tuple[str, float, str, datetime, Optional[int]]] = []
        prev_cum: dict[str, int] = {}  # ticker → last cumulative volume
        for key in sorted_keys:
            ticker, price, source, ts, cum_vol = buckets[key]
            delta_vol: Optional[int] = None
            if cum_vol is not None:
                prev = prev_cum.get(ticker)
                if prev is not None and cum_vol >= prev:
                    delta_vol = cum_vol - prev
                # else: first bucket or volume reset — no delta
                prev_cum[ticker] = cum_vol
            result.append((ticker, price, source, ts, delta_vol))
        return result

    # =========================================================================
    # Market data recovery
    # =========================================================================

    async def _check_resubscribe(self, ticker: str) -> None:
        """Resubscribe to market data if prices have been missing too long."""
        count = self._consecutive_missing.get(ticker, 0) + 1
        self._consecutive_missing[ticker] = count

        if count < PRICE_MISSING_RESUBSCRIBE_THRESHOLD:
            return

        # Reset counter so we wait another full threshold before retrying
        self._consecutive_missing[ticker] = 0

        ibkr_client = self._get_ibkr_client_instance()
        if not ibkr_client or not ibkr_client.is_connected():
            return

        # Skip if auto-reconnect is already in progress — it will re-subscribe
        if ibkr_client._reconnect_task and not ibkr_client._reconnect_task.done():
            return

        log_warning(
            f"No price data for {ticker} after {PRICE_MISSING_RESUBSCRIBE_THRESHOLD}s, "
            f"resubscribing to market data"
        )
        await ibkr_client.resubscribe_market_data(ticker)

    # =========================================================================
    # Private methods - Price lookup implementations
    # =========================================================================

    def _get_ibkr_client_instance(self) -> Optional["IBKRClient"]:
        """Get the IBKRClient instance (if available)."""
        if not self.get_ibkr_client:
            return None
        return self.get_ibkr_client()

    def _get_ibkr_price(self, ticker: str) -> Optional[float]:
        """Get price from IBKR (non-blocking read from cached Ticker)."""
        ibkr_client = self._get_ibkr_client_instance()
        if not ibkr_client or not ibkr_client.is_connected():
            return None

        return ibkr_client.get_price(ticker)

    def _get_ibkr_volume(self, ticker: str) -> Optional[int]:
        """Get cumulative session volume from IBKR (non-blocking read from cached Ticker)."""
        ibkr_client = self._get_ibkr_client_instance()
        if not ibkr_client or not ibkr_client.is_connected():
            return None

        return ibkr_client.get_volume(ticker)

    async def _get_db_historical_prices(
        self,
        ticker: str,
        target_date: date,
        tz: tzinfo,
    ) -> list[PriceTimestampRow]:
        """Load historical prices from database."""
        db_pool = self.get_db_pool() if self.get_db_pool is not None else None
        if not db_pool:
            return []

        try:
            price_repo = PriceRepository(db_pool)
            return await price_repo.get_prices_for_date(ticker, target_date, str(tz))
        except Exception as e:  # noqa: BLE001 - DB lookup failure
            log_error(f"DB historical price lookup failed for {ticker}: {e}")
            return []


# Singleton instance
_price_service: Optional[PriceService] = None


def get_price_service() -> Optional[PriceService]:
    """Get global PriceService instance."""
    return _price_service


def init_price_service(
    get_db_pool: Callable[[], "asyncpg.Pool[asyncpg.Record]"],
    get_ibkr_client: Optional[Callable[[], Optional["IBKRClient"]]] = None,
) -> PriceService:
    """Initialize global PriceService instance."""
    global _price_service
    _price_service = PriceService(
        get_db_pool=get_db_pool,
        get_ibkr_client=get_ibkr_client,
    )
    log_info(f"PriceService initialized (interval={PRICE_POLLING_INTERVAL_SECONDS}s)")
    return _price_service
