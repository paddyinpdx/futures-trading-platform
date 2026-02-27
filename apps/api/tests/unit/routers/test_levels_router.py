"""
Unit tests for levels router merge logic.

The GET /levels/current endpoint merges DB levels with freshly computed
MA/VWAP levels, preferring computed values when names overlap.
"""

from datetime import datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from routers.levels import _add_icons, get_current_levels


def _make_db_level(name: str, price: float, source: str, display_name: str | None = None) -> dict:
    """Create a dict matching LevelSummaryRow shape."""
    return {
        "name": name,
        "display_name": display_name or name,
        "price": Decimal(str(price)),
        "source": source,
        "timestamp": datetime(2026, 2, 27, 12, 0, 0),
    }


def _make_computed_level(
    name: str, price: float, source: str, display_name: str | None = None
) -> dict:
    """Create a dict matching compute_ma_levels_for_date output."""
    return {
        "name": name,
        "display_name": display_name or name,
        "price": price,
        "source": source,
        "timestamp": datetime(2026, 2, 27, 12, 0, 0),
    }


def _build_repos(db_levels: list[dict]) -> MagicMock:
    """Build a mock Repositories with the given DB levels."""
    repos = MagicMock()
    repos.levels.get_current_levels = AsyncMock(return_value=db_levels)
    repos.db = MagicMock()
    return repos


class TestLevelsRouterMerge:
    """Test the merge logic in get_current_levels()."""

    @pytest.mark.asyncio
    @patch("context.time.compute_ma_levels_for_date")
    async def test_computed_level_replaces_db_level_with_same_name(self, mock_compute: AsyncMock):
        """When computed output has same name as DB level, computed wins."""
        db_levels = [
            _make_db_level("5m8EMA", 6010, "MA"),
            _make_db_level("prior_rth_high", 6050, "KDL"),
        ]
        computed = [
            _make_computed_level("5m8EMA", 6015, "MA"),
        ]
        mock_compute.return_value = computed
        repos = _build_repos(db_levels)

        result = await get_current_levels(ticker="MES", target_date=None, repos=repos)

        items = result["items"]
        names = [item["name"] for item in items]

        # 5m8EMA appears exactly once — the computed version
        assert names.count("5m8EMA") == 1
        ema = next(i for i in items if i["name"] == "5m8EMA")
        assert ema["price"] == 6015  # computed value, not DB's 6010

        # DB-only level survives
        assert "prior_rth_high" in names

    @pytest.mark.asyncio
    @patch("context.time.compute_ma_levels_for_date")
    async def test_db_levels_kept_when_not_in_computed(self, mock_compute: AsyncMock):
        """DB levels with names not in computed output are preserved."""
        db_levels = [
            _make_db_level("prior_rth_high", 6050, "KDL"),
            _make_db_level("prior_rth_low", 5970, "KDL"),
            _make_db_level("settlement", 6000, "KDL"),
        ]
        computed = [
            _make_computed_level("5m8EMA", 6015, "MA"),
        ]
        mock_compute.return_value = computed
        repos = _build_repos(db_levels)

        result = await get_current_levels(ticker="MES", target_date=None, repos=repos)

        names = {item["name"] for item in result["items"]}
        assert names == {"prior_rth_high", "prior_rth_low", "settlement", "5m8EMA"}

    @pytest.mark.asyncio
    @patch("context.time.compute_ma_levels_for_date")
    async def test_empty_compute_preserves_all_db_levels(self, mock_compute: AsyncMock):
        """When compute returns nothing, all DB levels pass through."""
        db_levels = [
            _make_db_level("prior_rth_high", 6050, "KDL"),
            _make_db_level("5m8EMA", 6010, "MA"),
        ]
        mock_compute.return_value = []
        repos = _build_repos(db_levels)

        result = await get_current_levels(ticker="MES", target_date=None, repos=repos)

        names = {item["name"] for item in result["items"]}
        assert names == {"prior_rth_high", "5m8EMA"}
        assert result["count"] == 2

    @pytest.mark.asyncio
    @patch("context.time.compute_ma_levels_for_date")
    async def test_no_duplicate_level_names(self, mock_compute: AsyncMock):
        """Same-name level from DB and compute must appear only once."""
        db_levels = [
            _make_db_level("rvw_d", 5990, "RVW"),
            _make_db_level("5m8EMA", 6010, "MA"),
            _make_db_level("prior_rth_high", 6050, "KDL"),
        ]
        computed = [
            _make_computed_level("rvw_d", 5995, "RVW"),
            _make_computed_level("5m8EMA", 6015, "MA"),
        ]
        mock_compute.return_value = computed
        repos = _build_repos(db_levels)

        result = await get_current_levels(ticker="MES", target_date=None, repos=repos)

        names = [item["name"] for item in result["items"]]
        assert len(names) == len(set(names)), f"Duplicate names found: {names}"
        assert len(names) == 3  # prior_rth_high + 2 computed


class TestAddIcons:
    """Test the _add_icons helper."""

    def test_ma_source_gets_chart_icon(self):
        level = {"name": "5m8EMA", "source": "MA"}
        result = _add_icons(level)  # type: ignore[arg-type]
        assert result["icons"] == "📈"

    def test_rvw_source_gets_wave_icon(self):
        level = {"name": "rvw_d", "source": "RVW"}
        result = _add_icons(level)  # type: ignore[arg-type]
        assert result["icons"] == "〰️"

    def test_2dvw_source_gets_wave_icon(self):
        level = {"name": "2dvw", "source": "2DVW"}
        result = _add_icons(level)  # type: ignore[arg-type]
        assert result["icons"] == "〰️"

    def test_vwap_in_name_gets_wave_icon(self):
        level = {"name": "some_vwap_level", "source": "OTHER"}
        result = _add_icons(level)  # type: ignore[arg-type]
        assert result["icons"] == "〰️"

    def test_kdl_source_gets_ruler_icon(self):
        level = {"name": "prior_rth_high", "source": "KDL"}
        result = _add_icons(level)  # type: ignore[arg-type]
        assert result["icons"] == "📏"

    def test_poc_source_gets_ruler_icon(self):
        level = {"name": "poc", "source": "POC"}
        result = _add_icons(level)  # type: ignore[arg-type]
        assert result["icons"] == "📏"

    def test_unknown_source_gets_default_icon(self):
        level = {"name": "mystery", "source": "UNKNOWN"}
        result = _add_icons(level)  # type: ignore[arg-type]
        assert result["icons"] == "📊"
