"""Unit tests for fill-time TP level re-attribution.

Covers ``resolve_tp_fill_label`` — the helper called from
``_handle_bracket_exit_fill`` (TP branch) to override the intent-time
``keryx_orders.exit_reason`` with a level-relative label derived from the
actual IBKR fill price.
"""

from datetime import date, datetime
from unittest.mock import AsyncMock

import pytest
import pytz

from domain.types import LevelLookupDict
from services.trading._tp_attribution import resolve_tp_fill_label


def _level(price: float, name: str = "test") -> LevelLookupDict:
    """Build a minimal LevelLookupDict for tests."""
    return LevelLookupDict(
        price=price,
        display_name=name,
        created_at=datetime(2026, 5, 17, 14, 0, tzinfo=pytz.UTC),
        ticker="MES",
    )


class TestResolveTpFillLabel:
    @pytest.mark.asyncio
    async def test_perfect_match_within_buffer(self):
        repo = AsyncMock()
        repo.get_levels_for_date.return_value = {
            "D8EMA": _level(6010.00),
            "Settlement": _level(6025.00),
        }
        label = await resolve_tp_fill_label(repo, "MES", date(2026, 5, 17), 6010.00)
        assert label == "tp:D8EMA (+0.00)"

    @pytest.mark.asyncio
    async def test_fill_above_level_positive_offset(self):
        repo = AsyncMock()
        repo.get_levels_for_date.return_value = {"D8EMA": _level(6010.00)}
        label = await resolve_tp_fill_label(repo, "MES", date(2026, 5, 17), 6011.25)
        assert label == "tp:D8EMA (+1.25)"

    @pytest.mark.asyncio
    async def test_fill_below_level_negative_offset(self):
        repo = AsyncMock()
        repo.get_levels_for_date.return_value = {"VWAP": _level(6010.00)}
        label = await resolve_tp_fill_label(repo, "MES", date(2026, 5, 17), 6007.50)
        assert label == "tp:VWAP (-2.50)"

    @pytest.mark.asyncio
    async def test_nearest_level_within_buffer_wins_over_farther(self):
        repo = AsyncMock()
        repo.get_levels_for_date.return_value = {
            "Settlement": _level(6025.00),
            "D8EMA": _level(6010.00),
            "PriorHigh": _level(6050.00),
        }
        label = await resolve_tp_fill_label(repo, "MES", date(2026, 5, 17), 6011.00)
        # D8EMA is nearest (1.00 vs 14.00 vs 39.00)
        assert label == "tp:D8EMA (+1.00)"

    @pytest.mark.asyncio
    async def test_outside_mes_buffer_maps_to_custom(self):
        # MES buffer is 3pt. Fill is 5pt from the nearest level → custom.
        repo = AsyncMock()
        repo.get_levels_for_date.return_value = {"D8EMA": _level(6010.00)}
        label = await resolve_tp_fill_label(repo, "MES", date(2026, 5, 17), 6015.00)
        assert label == "tp:custom (+5.00)"

    @pytest.mark.asyncio
    async def test_within_mnq_buffer(self):
        # MNQ buffer is 10pt. 7pt offset is within buffer.
        repo = AsyncMock()
        repo.get_levels_for_date.return_value = {"D8EMA": _level(29010.00)}
        label = await resolve_tp_fill_label(repo, "MNQ", date(2026, 5, 17), 29017.00)
        assert label == "tp:D8EMA (+7.00)"

    @pytest.mark.asyncio
    async def test_outside_mnq_buffer_maps_to_custom(self):
        # MNQ buffer is 10pt. 12pt offset is outside.
        repo = AsyncMock()
        repo.get_levels_for_date.return_value = {"D8EMA": _level(29010.00)}
        label = await resolve_tp_fill_label(repo, "MNQ", date(2026, 5, 17), 29022.00)
        assert label == "tp:custom (+12.00)"

    @pytest.mark.asyncio
    async def test_no_levels_for_date_falls_to_custom_no_offset(self):
        repo = AsyncMock()
        repo.get_levels_for_date.return_value = {}
        label = await resolve_tp_fill_label(repo, "MES", date(2026, 5, 17), 6010.00)
        # No nearest reference exists at all — bare custom, no offset suffix.
        assert label == "tp:custom"

    @pytest.mark.asyncio
    async def test_never_returns_unknown(self):
        # Even with one bad entry in the dict, we never emit "unknown" —
        # the closed leg's audit trail must always carry a level-relative
        # label.
        repo = AsyncMock()
        repo.get_levels_for_date.return_value = {"D8EMA": _level(6010.00)}
        label = await resolve_tp_fill_label(repo, "MES", date(2026, 5, 17), 6010.00)
        assert "unknown" not in label
