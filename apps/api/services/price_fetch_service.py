"""
Price Fetch Service — single source of truth for reading prices in the correct frame.

All price reads that need rollover-adjusted (continuous) prices MUST go through
this service. Direct PriceRepository reads return raw contract-specific prices
and should only be used for IBKR order placement or same-frame comparisons.

Two frames:
- **Continuous** (TV back-adjusted): For comparing against levels, zones, trade alerts.
  Use get_continuous_prices() / get_continuous_daily_closes().
- **Contract-specific** (raw): For IBKR order placement, same-contract comparisons.
  Use get_contract_prices().
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Callable, Optional, cast

from repositories.contract_rollovers import ContractRolloverRepository
from repositories.prices import PriceRepository
from utils.logger import log_info, log_warning
from utils.time import today_pt

if TYPE_CHECKING:
    import asyncpg


# Module-level cache for roll offset maps (per ticker, stable within a session)
_offset_map_cache: dict[str, dict[str, float]] = {}

# Cache for roll schedule rows (needed for daily close date→contract inference)
_roll_schedule_cache: dict[str, list[dict[str, object]]] = {}


def invalidate_offset_cache() -> None:
    """Clear caches after a new rollover is detected."""
    _offset_map_cache.clear()
    _roll_schedule_cache.clear()


class PriceFetchService:
    """Single source of truth for fetching prices in the correct reference frame."""

    def __init__(
        self,
        get_db_pool: Callable[[], "asyncpg.Pool[asyncpg.Record]"],
    ) -> None:
        self._get_db_pool = get_db_pool

    # =========================================================================
    # PUBLIC API
    # =========================================================================

    async def get_continuous_prices(
        self,
        ticker: str,
        target_date: date,
        timezone: str,
        warmup_days: int = 0,
    ) -> list[tuple[datetime, float]]:
        """Get prices in TV continuous (back-adjusted) frame.

        Args:
            ticker: Underlying ticker (e.g., "MNQ")
            target_date: Date to load prices for
            timezone: Timezone string (e.g., "US/Pacific")
            warmup_days: Number of prior calendar days to include for EMA/SMA seeding.
                         0 = target_date only.

        Returns:
            List of (timestamp, price) tuples with rollover offset applied.
        """
        from datetime import timedelta

        db_pool = self._get_db_pool()
        price_repo = PriceRepository(db_pool)
        offset_map = await self._load_offset_map(db_pool, ticker)

        all_prices: list[tuple[datetime, float]] = []

        # Load warmup days + target day
        start_date = target_date - timedelta(days=warmup_days)
        current = start_date
        while current <= target_date:
            rows = await price_repo.get_prices_for_date(ticker, current, timezone)
            for row in rows:
                ct = row.get("contract_ticker")
                offset = offset_map.get(ct or "", 0.0)
                all_prices.append((row["timestamp"], row["price"] + offset))
            current += timedelta(days=1)

        return all_prices

    async def get_continuous_prices_from(
        self, ticker: str, start: "datetime"
    ) -> list[tuple["datetime", float]]:
        """Every tick from `start` onwards, in TV continuous (back-adjusted) frame.

        For history replays that span an unknown number of days and must compare against
        TV-sourced prices (zone boundaries, gap fill levels). The per-tick offset is keyed
        on each row's own contract, so a window crossing a rollover stays coherent — the
        June 2026 MES roll alone is 64.5 points.
        """
        db_pool = self._get_db_pool()
        offset_map = await self._load_offset_map(db_pool, ticker)
        rows = await PriceRepository(db_pool).get_prices_from(ticker, start)
        return [(ts, price + offset_map.get(ct or "", 0.0)) for ts, price, ct in rows]

    async def get_continuous_prices_between(
        self, ticker: str, start: "datetime", end: "datetime"
    ) -> list[tuple["datetime", float]]:
        """Every tick in [start, end], in TV continuous (back-adjusted) frame. Bounded BOTH ends
        for a historical assessment window ending at a chosen moment — no look-ahead past `end`.
        Per-tick offset keyed on each row's own contract, so a window crossing a rollover stays
        coherent."""
        db_pool = self._get_db_pool()
        offset_map = await self._load_offset_map(db_pool, ticker)
        rows = await PriceRepository(db_pool).get_prices_between(ticker, start, end)
        return [(ts, price + offset_map.get(ct or "", 0.0)) for ts, price, ct in rows]

    async def get_continuous_prices_with_volume(
        self,
        ticker: str,
        target_date: date,
        timezone: str,
        warmup_days: int = 0,
    ) -> list[tuple[datetime, float, int]]:
        """Same as get_continuous_prices but also returns per-tick volume (the rollover
        offset shifts price only, never volume). For anchored-VWAP analysis."""
        from datetime import timedelta

        db_pool = self._get_db_pool()
        price_repo = PriceRepository(db_pool)
        offset_map = await self._load_offset_map(db_pool, ticker)

        out: list[tuple[datetime, float, int]] = []
        start_date = target_date - timedelta(days=warmup_days)
        current = start_date
        while current <= target_date:
            rows = await price_repo.get_prices_for_date(ticker, current, timezone)
            for row in rows:
                ct = row.get("contract_ticker")
                offset = offset_map.get(ct or "", 0.0)
                out.append((row["timestamp"], row["price"] + offset, row.get("volume") or 0))
            current += timedelta(days=1)

        return out

    async def get_continuous_hourly_closes(
        self, ticker: str, start_date: date, end_date: date
    ) -> list[tuple[datetime, float]]:
        """Offset-adjusted last-price-per-hour over [start_date, end_date] inclusive,
        in ONE query. For slow HTF indicators (e.g. the 4H-200-SMA regime filter):
        building a >=1h-bar series from these hourly closes is bit-identical to building
        it from raw ticks (the bar close is the last price in the bar either way), but
        loads ~hundreds of rows instead of millions. Do NOT use for sub-1h indicators."""
        from datetime import timedelta, timezone

        db_pool = self._get_db_pool()
        offset_map = await self._load_offset_map(db_pool, ticker)
        start_utc = datetime(start_date.year, start_date.month, start_date.day, tzinfo=timezone.utc)
        end_utc = datetime(
            end_date.year, end_date.month, end_date.day, tzinfo=timezone.utc
        ) + timedelta(days=1)
        rows = await PriceRepository(db_pool).get_hourly_closes(ticker, start_utc, end_utc)
        return [
            (
                cast("datetime", r["hour"]),
                float(cast("float", r["close"]))
                + offset_map.get(cast("str", r["contract_ticker"]) or "", 0.0),
            )
            for r in rows
        ]

    async def get_contract_prices(
        self,
        ticker: str,
        target_date: date,
        timezone: str,
    ) -> list[tuple[datetime, float]]:
        """Get raw contract-specific prices (no rollover adjustment).

        Use for IBKR order placement or same-frame comparisons.
        """
        db_pool = self._get_db_pool()
        price_repo = PriceRepository(db_pool)
        rows = await price_repo.get_prices_for_date(ticker, target_date, timezone)
        return [(row["timestamp"], row["price"]) for row in rows]

    async def get_continuous_daily_closes(
        self,
        ticker: str,
        as_of_date: date,
        lookback_days: int,
    ) -> list[tuple[date, float]]:
        """Get daily closes in TV continuous frame.

        Uses date-based contract inference since daily_closes table
        has no contract_ticker column.
        """
        from datetime import timedelta

        db_pool = self._get_db_pool()
        offset_map = await self._load_offset_map(db_pool, ticker)
        roll_schedule = await self._load_roll_schedule(db_pool, ticker)

        start_date = as_of_date - timedelta(days=lookback_days)

        rows = await db_pool.fetch(
            """
            SELECT trading_date, close_price
            FROM daily_closes
            WHERE ticker = $1
              AND trading_date >= $2
              AND trading_date <= $3
            ORDER BY trading_date
            """,
            ticker,
            start_date,
            as_of_date,
        )

        daily_closes = [(row["trading_date"], float(row["close_price"])) for row in rows]
        return self._apply_offsets_daily(daily_closes, offset_map, roll_schedule)

    async def to_contract_frame(
        self,
        ticker: str,
        target_date: date,
        tv_price: Decimal,
    ) -> tuple[Decimal, Optional[str]]:
        """Push a TV back-adjusted price DOWN into the raw contract frame of `target_date`.

        The mirror of `get_continuous_prices_from`, which lifts raw prices UP into the TV
        frame. Use this one when the comparison has to happen in SQL against the `prices`
        table rather than in Python over ticks — it also hands back the contract that was
        active, so the caller can pin it and not straddle a rollover.

        Returns (raw price, contract_ticker).
        """
        db_pool = self._get_db_pool()
        contract = await PriceRepository(db_pool).get_contract_ticker_for_date(ticker, target_date)
        offset = await self.get_price_offset(ticker, target_date)
        return tv_price - Decimal(str(offset)), contract

    async def get_price_offset(
        self,
        ticker: str,
        target_date: date,
    ) -> float:
        """Get the cumulative rollover offset for a specific date.

        Looks up which contract was active on target_date and returns its
        cumulative offset. Returns 0.0 for the current contract.
        """
        db_pool = self._get_db_pool()
        price_repo = PriceRepository(db_pool)
        contract_ticker = await price_repo.get_contract_ticker_for_date(ticker, target_date)

        if not contract_ticker:
            return 0.0

        offset_map = await self._load_offset_map(db_pool, ticker)
        return offset_map.get(contract_ticker, 0.0)

    # =========================================================================
    # OFFSET COMPUTATION (absorbed from context/time.py)
    # =========================================================================

    async def _load_offset_map(
        self,
        db_pool: "asyncpg.Pool[asyncpg.Record]",
        ticker: str,
    ) -> dict[str, float]:
        """Build contract_ticker ��� cumulative_offset mapping.

        Each contract's offset is the sum of all roll offsets from that contract
        to the current (latest) contract. The current contract has offset 0.

        Example for MNQ with rolls Z25→H26 (+250.75) and H26→M6 (+214.50):
            {"MNQZ25": 465.25, "MNQZ5": 465.25, "MNQH26": 214.50, "MNQH6": 214.50}
        Both year conventions are registered (Databento 2-digit, IBKR 1-digit
        localSymbol) so the lookup matches either source. The current contract is
        absent, so .get(contract_ticker, 0.0) returns 0.0 for it.

        Cached per ticker for process lifetime (invalidated on rollover detection).
        """
        if ticker in _offset_map_cache:
            return _offset_map_cache[ticker]

        roll_schedule = await self._load_roll_schedule(db_pool, ticker)

        # Guard against the silent-underadjustment bug: a roll that has already
        # happened but whose offset_points is NULL is dropped from the map below,
        # which silently under-adjusts every contract before it (the 2026-07 MES
        # Jun-15 incident). Future rolls with NULL are expected (not yet measured).
        today = today_pt()
        missing = [
            r
            for r in roll_schedule
            if r["offset_points"] is None and cast(date, r["roll_date"]) <= today
        ]
        if missing:
            earliest = min(cast(date, r["roll_date"]) for r in missing)
            log_warning(
                f"PriceFetchService: {ticker} has {len(missing)} past rollover(s) with NULL "
                f"offset_points (earliest {earliest}). Continuous prices for contracts before the "
                f"missing roll(s) are UNDER-ADJUSTED. Fix: "
                f"python3 scripts/compute_roll_offsets.py --ticker {ticker}"
            )

        contract_offsets: dict[str, float] = {}
        cumulative = 0.0

        # Process in reverse (most recent roll first) to accumulate offsets
        rolls_with_offsets = [row for row in roll_schedule if row["offset_points"] is not None]
        for row in reversed(rolls_with_offsets):
            expiry_month = cast(str, row["expiry_month"]).strip()
            expiry_year = cast(int, row["expiry_year"])
            offset = float(cast(float, row["offset_points"]))
            cumulative += offset
            # Register both year conventions so the lookup matches whichever form
            # prices.contract_ticker holds: Databento writes 2-digit (MNQM26),
            # IBKR writes the canonical 1-digit localSymbol (MNQM6).
            contract_offsets[f"{ticker}{expiry_month}{expiry_year}"] = cumulative
            contract_offsets[f"{ticker}{expiry_month}{expiry_year % 10}"] = cumulative

        _offset_map_cache[ticker] = contract_offsets
        return contract_offsets

    async def _load_roll_schedule(
        self,
        db_pool: "asyncpg.Pool[asyncpg.Record]",
        ticker: str,
    ) -> list[dict[str, object]]:
        """Load roll schedule from DB (cached)."""
        if ticker in _roll_schedule_cache:
            return _roll_schedule_cache[ticker]

        repo = ContractRolloverRepository(db_pool)
        schedule = await repo.get_roll_schedule(ticker)
        _roll_schedule_cache[ticker] = schedule
        return schedule

    @staticmethod
    def _apply_offsets_daily(
        daily_closes: list[tuple[date, float]],
        contract_offsets: dict[str, float],
        roll_schedule: list[dict[str, object]],
    ) -> list[tuple[date, float]]:
        """Adjust daily closes to TV frame using date-based contract inference.

        daily_closes table has no contract_ticker, so we infer the contract
        from the roll schedule's expiration_date boundaries.
        """
        if not contract_offsets or not daily_closes:
            return daily_closes

        # Build date→contract mapping from expiration dates
        boundaries: list[tuple[date, str]] = []
        for row in roll_schedule:
            if row["offset_points"] is None:
                continue
            exp = cast(date, row["expiration_date"])
            month = cast(str, row["expiry_month"]).strip()
            year = cast(int, row["expiry_year"])
            contract_sym = f"{month}{year}"
            for key in contract_offsets:
                if key.endswith(contract_sym):
                    boundaries.append((exp, key))
                    break

        boundaries.sort()

        def contract_for_date(d: date) -> str:
            for exp_date, contract in boundaries:
                if d <= exp_date:
                    return contract
            return ""  # Current contract (offset 0)

        return [
            (d, price + contract_offsets.get(contract_for_date(d), 0.0))
            for d, price in daily_closes
        ]


# =========================================================================
# Singleton
# =========================================================================

_service: Optional[PriceFetchService] = None


def get_price_fetch_service() -> Optional[PriceFetchService]:
    """Get global PriceFetchService instance."""
    return _service


def init_price_fetch_service(
    get_db_pool: Callable[[], "asyncpg.Pool[asyncpg.Record]"],
) -> PriceFetchService:
    """Initialize global PriceFetchService instance."""
    global _service
    _service = PriceFetchService(get_db_pool=get_db_pool)
    log_info("PriceFetchService initialized")
    return _service
