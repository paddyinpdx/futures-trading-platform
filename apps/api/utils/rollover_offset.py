"""
Rollover offset for display — adjusts native contract prices to TV's back-adjusted frame.

After CSV backfill, levels/zones are in TV's current frame (e.g., M6). But prices
in the DB are in their native contract frame (e.g., H26). This module provides a
single function to compute the offset needed to align them for display.

Used by API endpoints that serve price data to the dashboard. NOT used by the
backtester (which has its own adjustment in TimeContext).
"""

from datetime import date

_offset_cache: dict[tuple[str, date], float] = {}


async def get_price_offset_for_date(db, ticker: str, target_date: date) -> float:
    """Get the rollover offset to convert native contract prices to TV frame.

    Returns 0.0 for the current contract (no adjustment needed).
    Returns the cumulative offset for older contracts.

    Cached per (ticker, date) for the lifetime of the process.
    """
    cache_key = (ticker, target_date)
    if cache_key in _offset_cache:
        return _offset_cache[cache_key]

    from repositories.prices import PriceRepository

    repo = PriceRepository(db)
    contract_ticker = await repo.get_contract_ticker_for_date(ticker, target_date)

    if not contract_ticker:
        _offset_cache[cache_key] = 0.0
        return 0.0

    from context.time import _load_contract_offset_map

    contract_offsets = await _load_contract_offset_map(db, ticker)
    offset = contract_offsets.get(contract_ticker, 0.0)
    _offset_cache[cache_key] = offset
    return offset
