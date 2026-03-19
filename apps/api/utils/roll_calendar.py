"""
CME Equity Index Futures Roll Calendar

Computes quarterly roll windows for ES/NQ/MES/MNQ futures.

Schedule:
- Contract months: March (H), June (M), September (U), December (Z)
- Expiration: 3rd Friday of the contract month
- Official roll date: Monday before the 3rd Friday
- Roll window: Friday before roll Monday through roll Monday
  (IBKR may switch on Sunday Globex open, TV catches up ~24h later)
"""

from datetime import date, timedelta
from functools import lru_cache
from typing import NamedTuple

# Contract month codes in order
_ROLL_MONTHS = [3, 6, 9, 12]
_MONTH_CODES = {3: "H", 6: "M", 9: "U", 12: "Z"}

# Ordered cycle for determining old → new transitions
_MONTH_CODE_CYCLE = ["H", "M", "U", "Z"]


class RollWindow(NamedTuple):
    """A quarterly futures contract roll window."""

    roll_monday: date  # Official CME roll date (Mon before 3rd Fri)
    expiration: date  # 3rd Friday of contract month
    window_start: date  # Friday before roll Monday (IBKR may switch Sun)
    window_end: date  # Roll Monday (TV catches up by EOD)
    old_month_code: str  # e.g., "Z" (expiring)
    new_month_code: str  # e.g., "H" (new front month)


def _third_friday(year: int, month: int) -> date:
    """Compute the 3rd Friday of a given month."""
    first_day = date(year, month, 1)
    days_until_friday = (4 - first_day.weekday()) % 7
    first_friday = first_day + timedelta(days=days_until_friday)
    return first_friday + timedelta(days=14)


@lru_cache(maxsize=8)
def get_roll_windows(year: int) -> tuple[RollWindow, ...]:
    """Return roll windows for a given year.

    Also includes the Q4→Q1 roll from the previous year's December
    if its window falls in January.

    Returns a tuple (not list) for lru_cache hashability.
    """
    windows: list[RollWindow] = []

    # Include previous year's December roll if its window extends into this year
    prev_dec_exp = _third_friday(year - 1, 12)
    prev_dec_monday = prev_dec_exp - timedelta(days=4)
    prev_dec_window_start = prev_dec_monday - timedelta(days=3)
    if prev_dec_window_start.year == year or prev_dec_monday.year == year:
        windows.append(
            RollWindow(
                roll_monday=prev_dec_monday,
                expiration=prev_dec_exp,
                window_start=prev_dec_window_start,
                window_end=prev_dec_monday,
                old_month_code="Z",
                new_month_code="H",
            )
        )

    for month in _ROLL_MONTHS:
        expiration = _third_friday(year, month)
        roll_monday = expiration - timedelta(days=4)
        window_start = roll_monday - timedelta(days=3)

        old_code = _MONTH_CODES[month]
        new_code = _MONTH_CODE_CYCLE[(_MONTH_CODE_CYCLE.index(old_code) + 1) % 4]

        windows.append(
            RollWindow(
                roll_monday=roll_monday,
                expiration=expiration,
                window_start=window_start,
                window_end=roll_monday,
                old_month_code=old_code,
                new_month_code=new_code,
            )
        )

    return tuple(windows)


def get_contract_for_date(d: date) -> str:
    """Return the front-month contract code for a given date.

    E.g., 2026-01-15 → 'H' (March is front month from Dec roll to Mar roll).
    The front month changes on roll Monday.
    """
    # Build sorted transitions from surrounding years
    transitions: list[tuple[date, str]] = []
    for year in (d.year - 1, d.year, d.year + 1):
        for w in get_roll_windows(year):
            transitions.append((w.roll_monday, w.new_month_code))
    transitions.sort()

    # Walk transitions — last one where roll_date <= d is the active contract
    active_code = transitions[0][1]
    for roll_date, new_code in transitions:
        if d >= roll_date:
            active_code = new_code
        else:
            break

    return active_code


def crosses_roll_window(start: date, end: date) -> list[RollWindow] | None:
    """Check if a date range overlaps any roll window.

    Returns overlapping roll window(s), or None if clean.
    """
    overlapping: list[RollWindow] = []
    for year in {start.year, end.year}:
        for w in get_roll_windows(year):
            if w.window_start <= end and w.window_end >= start:
                overlapping.append(w)

    return overlapping if overlapping else None
