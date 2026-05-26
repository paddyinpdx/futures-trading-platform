"""Unit tests for LevelCrossSubscriber."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timezone
from typing import Iterator, NamedTuple
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from events import PriceUpdatedEvent
from subscribers.level_cross_subscriber import (
    LevelCrossSubscriber,
    _BAR_INTERVAL,
)


def _make_subscriber() -> LevelCrossSubscriber:
    pool = MagicMock()
    return LevelCrossSubscriber(get_db_pool=lambda: pool)


def _make_event(
    price: float,
    timestamp: datetime,
    ticker: str = "MNQ",
) -> PriceUpdatedEvent:
    return PriceUpdatedEvent(
        ticker=ticker,
        price=price,
        timestamp=timestamp,
        time_context=None,
    )


def _ts(epoch: int) -> datetime:
    """UTC datetime from epoch seconds."""
    return datetime.fromtimestamp(epoch, tz=timezone.utc)


# Base epoch aligned to a 60-second boundary
_BASE = 1743570000


def _level_rows(*levels: tuple[str, float]) -> list[dict]:
    return [{"name": name, "price": price} for name, price in levels]


class _Mocks(NamedTuple):
    repo: MagicMock
    announce: MagicMock
    now_pt: MagicMock


@contextmanager
def _patch_levels(
    levels: list[dict],
    *,
    tts_enabled: bool = True,
    trading_date: date = date(2026, 4, 1),
    levels_side_effect: list[list[dict]] | None = None,
) -> Iterator[_Mocks]:
    """Patch LevelRepository, announce, tts_enabled, and trading_date_for."""
    with (
        patch("repositories.levels.LevelRepository") as MockRepo,
        patch("subscribers.level_cross_subscriber.announce") as mock_announce,
        patch(
            "subscribers.level_cross_subscriber.tts_enabled",
            new_callable=AsyncMock,
            return_value=tts_enabled,
        ),
        patch(
            "subscribers.level_cross_subscriber.trading_date_for",
            return_value=trading_date,
        ),
        patch("subscribers.level_cross_subscriber.now_pt") as mock_now,
    ):
        mock_repo = MagicMock()
        if levels_side_effect:
            mock_repo.get_current_levels = AsyncMock(side_effect=levels_side_effect)
        else:
            mock_repo.get_current_levels = AsyncMock(return_value=levels)
        MockRepo.return_value = mock_repo
        mock_now.return_value = datetime(2026, 4, 1, 12, 0, 0, tzinfo=timezone.utc)
        yield _Mocks(repo=mock_repo, announce=mock_announce, now_pt=mock_now)


async def _drive_cross(
    sub: LevelCrossSubscriber,
    close1: float,
    close2: float,
    bar_offset: int = 0,
) -> None:
    """Drive two consecutive bar closes through the subscriber."""
    base = _BASE + bar_offset * _BAR_INTERVAL
    await sub.handle(_make_event(close1, _ts(base)))
    await sub.handle(_make_event(close1, _ts(base + 30)))
    await sub.handle(_make_event(close2, _ts(base + _BAR_INTERVAL)))
    await sub.handle(_make_event(close2, _ts(base + _BAR_INTERVAL + 30)))
    await sub.handle(_make_event(close2, _ts(base + 2 * _BAR_INTERVAL)))


class TestBacktestSkip:
    @pytest.mark.asyncio
    async def test_skips_backtest_events(self) -> None:
        sub = _make_subscriber()
        event = PriceUpdatedEvent(
            ticker="MNQ",
            price=24000.0,
            timestamp=_ts(_BASE),
            time_context=MagicMock(),
        )
        await sub.handle(event)
        assert sub._last_bar_bucket == {}


class TestBarBucketing:
    @pytest.mark.asyncio
    async def test_first_tick_initializes_state(self) -> None:
        sub = _make_subscriber()
        await sub.handle(_make_event(24000.0, _ts(_BASE)))
        assert "MNQ" in sub._last_bar_bucket
        assert sub._last_bar_close["MNQ"] is None

    @pytest.mark.asyncio
    async def test_same_bar_updates_price_no_cross_check(self) -> None:
        sub = _make_subscriber()
        await sub.handle(_make_event(24000.0, _ts(_BASE)))
        await sub.handle(_make_event(24010.0, _ts(_BASE + 30)))
        assert sub._current_bar_price["MNQ"] == 24010.0
        assert sub._last_bar_close["MNQ"] is None

    @pytest.mark.asyncio
    async def test_new_bar_advances_state(self) -> None:
        sub = _make_subscriber()
        await sub.handle(_make_event(24000.0, _ts(_BASE)))
        await sub.handle(_make_event(24010.0, _ts(_BASE + 30)))
        await sub.handle(_make_event(24020.0, _ts(_BASE + _BAR_INTERVAL)))
        assert sub._last_bar_close["MNQ"] == 24010.0
        assert sub._current_bar_price["MNQ"] == 24020.0


class TestLevelCrossDetection:
    """Core cross detection: prev_close on one side, bar_close on the other."""

    @pytest.mark.asyncio
    async def test_detects_cross_below(self) -> None:
        sub = _make_subscriber()
        with _patch_levels(_level_rows(("settlement", 24200.0))) as mocks:
            await _drive_cross(sub, close1=24210.0, close2=24190.0)

            mocks.announce.assert_called_once()
            msg = mocks.announce.call_args[0][0]
            assert "below" in msg
            assert "settlement" in msg
            # New format: "Price did a 5 minute close N points below settlement"
            # Distance = |24190 - 24200| = 10
            assert "10 points" in msg

    @pytest.mark.asyncio
    async def test_detects_cross_above(self) -> None:
        sub = _make_subscriber()
        with _patch_levels(_level_rows(("prior_rth_high", 24200.0))) as mocks:
            await _drive_cross(sub, close1=24190.0, close2=24210.0)

            mocks.announce.assert_called_once()
            msg = mocks.announce.call_args[0][0]
            assert "above" in msg
            assert "prior R T H high" in msg

    @pytest.mark.asyncio
    async def test_no_cross_when_price_stays_on_same_side(self) -> None:
        sub = _make_subscriber()
        with _patch_levels(_level_rows(("settlement", 24200.0))) as mocks:
            await _drive_cross(sub, close1=24210.0, close2=24220.0)
            mocks.announce.assert_not_called()


class TestCooldown:
    @pytest.mark.asyncio
    async def test_cooldown_prevents_reannouncement(self) -> None:
        sub = _make_subscriber()
        with _patch_levels(_level_rows(("settlement", 24200.0))) as mocks:
            # First cross
            await _drive_cross(sub, close1=24210.0, close2=24190.0)
            assert mocks.announce.call_count == 1

            # Second cross within cooldown (5 min later)
            mocks.now_pt.return_value = datetime(2026, 4, 1, 12, 5, 0, tzinfo=timezone.utc)
            await _drive_cross(sub, close1=24210.0, close2=24190.0, bar_offset=3)
            assert mocks.announce.call_count == 1

    @pytest.mark.asyncio
    async def test_announces_again_after_cooldown_expires(self) -> None:
        sub = _make_subscriber()
        with _patch_levels(_level_rows(("settlement", 24200.0))) as mocks:
            # First cross
            await _drive_cross(sub, close1=24210.0, close2=24190.0)
            assert mocks.announce.call_count == 1

            # Cross again AFTER cooldown (16 min later)
            mocks.now_pt.return_value = datetime(2026, 4, 1, 12, 16, 0, tzinfo=timezone.utc)
            await _drive_cross(sub, close1=24210.0, close2=24190.0, bar_offset=3)
            assert mocks.announce.call_count == 2


class TestTTSPreferenceRespected:
    @pytest.mark.asyncio
    async def test_skips_announcement_when_tts_disabled(self) -> None:
        sub = _make_subscriber()
        with _patch_levels(_level_rows(("settlement", 24200.0)), tts_enabled=False) as mocks:
            await _drive_cross(sub, close1=24210.0, close2=24190.0)
            mocks.announce.assert_not_called()


class TestFreshLevelsPerBar:
    """Verifies the fix: levels are queried fresh each bar, not cached."""

    @pytest.mark.asyncio
    async def test_picks_up_updated_level_on_next_bar(self) -> None:
        """When settlement changes between bars, the new value is used."""
        sub = _make_subscriber()
        old = _level_rows(("settlement", 24100.0))
        new = _level_rows(("settlement", 24200.0))
        with _patch_levels(
            [],
            # _drive_cross with bar_offset=3 creates extra bar boundaries,
            # so 4 queries total: 1 from first drive, 3 from second
            levels_side_effect=[old, old, old, new],
        ) as mocks:
            # Both bars close at 24150: above old settlement 24100 → no cross
            await _drive_cross(sub, close1=24150.0, close2=24150.0)
            mocks.announce.assert_not_called()

            # Final bar: close=24210, prev=24150 → crosses above NEW settlement
            await _drive_cross(sub, close1=24150.0, close2=24210.0, bar_offset=3)
            mocks.announce.assert_called_once()
            assert "above" in mocks.announce.call_args[0][0]


class TestSessionDateBoundary:
    """Verifies trading_date_for is used, not today_pt."""

    @pytest.mark.asyncio
    async def test_session_change_resets_cooldowns(self) -> None:
        sub = _make_subscriber()
        with _patch_levels(_level_rows(("settlement", 24200.0))) as mocks:
            # Session 1 (April 1)
            await _drive_cross(sub, close1=24210.0, close2=24190.0)
            assert mocks.announce.call_count == 1

            # Session 2 (April 2) — same cross should announce again
            with patch(
                "subscribers.level_cross_subscriber.trading_date_for",
                return_value=date(2026, 4, 2),
            ):
                mocks.now_pt.return_value = datetime(2026, 4, 1, 22, 5, 0, tzinfo=timezone.utc)
                await _drive_cross(sub, close1=24210.0, close2=24190.0, bar_offset=3)
                assert mocks.announce.call_count == 2


class TestNoDbPool:
    @pytest.mark.asyncio
    async def test_handles_missing_pool_gracefully(self) -> None:
        sub = LevelCrossSubscriber(get_db_pool=lambda: None)
        with patch(
            "subscribers.level_cross_subscriber.trading_date_for",
            return_value=date(2026, 4, 1),
        ):
            await _drive_cross(sub, close1=24210.0, close2=24190.0)


class TestMultipleTickers:
    @pytest.mark.asyncio
    async def test_tracks_tickers_independently(self) -> None:
        sub = _make_subscriber()
        await sub.handle(_make_event(24200.0, _ts(_BASE), ticker="MNQ"))
        await sub.handle(_make_event(6000.0, _ts(_BASE), ticker="MES"))
        assert "MNQ" in sub._last_bar_bucket
        assert "MES" in sub._last_bar_bucket
