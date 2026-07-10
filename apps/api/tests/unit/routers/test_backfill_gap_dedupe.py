"""
Gaps are once-per-session STATE, not a sampled series.

Two defects let the 2026-07-09 MES KDL backfill insert 27 duplicate gap rows, every
one of them permanently unfilled: the additive coverage probe was levels-only, and
nothing ever replayed prices against a backfilled gap to resolve `filled_at`. The
(ticker, created_at) unique index didn't catch it because live rows land at :35:02
and Pine's time_close lands at :35:00.
"""

from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from constants.market import PT_TZ
from routers.alerts_backfill import _backfill_gap_fills, drop_gaps_already_covered


def _at(day: int, hour: int = 6, minute: int = 35, second: int = 0) -> datetime:
    return PT_TZ.localize(datetime(2026, 7, day, hour, minute, second))


def _csv_gap(day: int, ticker: str = "MES", direction: str = "up"):
    return {
        "created_at": _at(day),
        "ticker": ticker,
        "source": "KDL",
        "distance": Decimal("25.5"),
        "direction": direction,
        "fill_price": Decimal("6000"),
        "tv_alert_message": f"KDL|{ticker}1!|gap:25.5|gapfill:6000|gapdir:{direction}",
    }


def _live_gap(day: int, ticker: str = "MES", direction: str = "up", filled_at=None):
    return {
        "id": uuid4(),
        "ticker": ticker,
        "distance": Decimal("25.5"),
        "direction": direction,
        "fill_price": Decimal("6000"),
        "created_at": _at(day, second=2),  # live stamps NOW() at webhook receipt
        "filled_at": filled_at,
    }


def _repos(gaps_by_ticker=None, cross=None):
    """cross is the ordered list of find_first_price_cross results, one per unfilled gap."""
    gaps_by_ticker = gaps_by_ticker or {}
    return SimpleNamespace(
        alerts=SimpleNamespace(
            get_gaps_from=AsyncMock(side_effect=lambda t, _s: gaps_by_ticker.get(t, [])),
            mark_gaps_filled=AsyncMock(side_effect=lambda updates: len(updates)),
        ),
        prices=SimpleNamespace(find_first_price_cross=AsyncMock(side_effect=cross or [])),
    )


async def _replay(
    repos, offset: float = 0.0, start: datetime | None = None, contract: str = "MESU6"
):
    """PriceFetchService owns the frame conversion; here it just subtracts the offset."""

    async def _to_contract_frame(_ticker, _target_date, tv_price):
        return tv_price - Decimal(str(offset)), contract

    pfs = SimpleNamespace(to_contract_frame=AsyncMock(side_effect=_to_contract_frame))
    with patch("services.price_fetch_service.get_price_fetch_service", return_value=pfs):
        return await _backfill_gap_fills(repos, {"MES"}, start or _at(7))


class TestDropGapsAlreadyCovered:
    """A same-session live gap means skip, full stop — no tolerance window."""

    @pytest.mark.asyncio
    async def test_skips_session_the_live_feed_recorded(self):
        repos = _repos({"MES": [_live_gap(8)]})
        kept, skipped = await drop_gaps_already_covered(repos, [_csv_gap(8), _csv_gap(9)])
        assert skipped == 1
        assert [r["created_at"] for r in kept] == [_at(9)]

    @pytest.mark.asyncio
    async def test_two_second_offset_does_not_defeat_the_probe(self):
        """The unique index misses this; matching on trading date is what catches it."""
        repos = _repos({"MES": [_live_gap(9)]})
        assert await drop_gaps_already_covered(repos, [_csv_gap(9)]) == ([], 1)

    @pytest.mark.asyncio
    async def test_other_ticker_same_session_is_kept(self):
        repos = _repos({"MES": [_live_gap(8)], "MNQ": []})
        kept, skipped = await drop_gaps_already_covered(repos, [_csv_gap(8), _csv_gap(8, "MNQ")])
        assert skipped == 1
        assert [r["ticker"] for r in kept] == ["MNQ"]

    @pytest.mark.asyncio
    async def test_dead_window_passes_through_untouched(self):
        repos = _repos({"MES": []})
        rows = [_csv_gap(7), _csv_gap(8), _csv_gap(9)]
        assert await drop_gaps_already_covered(repos, rows) == (rows, 0)

    @pytest.mark.asyncio
    async def test_overnight_stamp_is_a_distinct_session(self):
        """A 16:00 PT row belongs to the NEXT trading date, so it never collides."""
        row = _csv_gap(8)
        row["created_at"] = _at(8, hour=16)
        repos = _repos({"MES": [_live_gap(8)]})
        kept, skipped = await drop_gaps_already_covered(repos, [row])
        assert (len(kept), skipped) == (1, 0)

    @pytest.mark.asyncio
    async def test_empty_input(self):
        assert await drop_gaps_already_covered(_repos(), []) == ([], 0)


class TestBackfillGapFills:
    """Mirrors the one live mechanism: mark_filled_gaps. Nothing retires an open gap."""

    @pytest.mark.asyncio
    async def test_price_crossing_stamps_the_moment_it_filled(self):
        crossed = _at(8, hour=9, minute=12)
        repos = _repos({"MES": [_live_gap(8), _live_gap(9)]}, cross=[crossed, None])

        assert await _replay(repos) == (1, 1)  # gap 8 filled; gap 9 never reached
        updates = repos.alerts.mark_gaps_filled.call_args[0][0]
        assert [ts for ts, _ in updates] == [crossed]

    @pytest.mark.asyncio
    async def test_an_unreached_gap_stays_open_rather_than_being_retired(self):
        """The old code stamped gap 8 with gap 9's created_at — a fill that never was."""
        repos = _repos({"MES": [_live_gap(8), _live_gap(9)]}, cross=[None, None])

        assert await _replay(repos) == (0, 2), "both stay open"
        assert repos.alerts.mark_gaps_filled.call_args[0][0] == []

    @pytest.mark.asyncio
    async def test_each_gap_is_searched_forward_without_an_end_bound(self):
        """An unfilled gap survives its session, so its window is not cut at the next gap."""
        repos = _repos({"MES": [_live_gap(8), _live_gap(9)]}, cross=[None, None])
        await _replay(repos)

        ends = [c.args[3] for c in repos.prices.find_first_price_cross.call_args_list]
        assert ends == [None, None]

    @pytest.mark.asyncio
    async def test_newest_uncrossed_gap_stays_open(self):
        repos = _repos({"MES": [_live_gap(9)]}, cross=[None])
        assert await _replay(repos) == (0, 1)

    @pytest.mark.asyncio
    async def test_already_filled_gaps_are_left_alone(self):
        repos = _repos({"MES": [_live_gap(8, filled_at=_at(8, hour=10))]})
        assert await _replay(repos) == (0, 0)
        repos.prices.find_first_price_cross.assert_not_called()

    @pytest.mark.asyncio
    async def test_threshold_is_converted_into_the_raw_contract_frame(self):
        """fill_price is TV back-adjusted; the June 2026 MES roll alone is 64.5 points.

        The conversion belongs to PriceFetchService.to_contract_frame — the router must
        not re-derive the offset math, or the two backfill post-steps drift apart.

        The threshold carries MES's 2 pt fill tolerance, applied ABOVE fill_price because
        an 'up' gap fills on a fall to the level.
        """
        repos = _repos({"MES": [_live_gap(8), _live_gap(9)]}, cross=[None, None])
        await _replay(repos, offset=64.5)

        ticker, contract, start, end, direction, threshold = (
            repos.prices.find_first_price_cross.call_args_list[0][0]
        )
        assert (ticker, contract, direction) == ("MES", "MESU6", "up")
        assert threshold == Decimal("6000") + Decimal("2.0") - Decimal("64.5")
        assert (start, end) == (_at(8, second=2), None)

    @pytest.mark.asyncio
    async def test_down_gap_puts_the_tolerance_band_below_the_level(self):
        repos = _repos({"MES": [_live_gap(8, direction="down")]}, cross=[None])
        await _replay(repos)

        threshold = repos.prices.find_first_price_cross.call_args_list[0][0][5]
        assert threshold == Decimal("6000") - Decimal("2.0")

    @pytest.mark.asyncio
    async def test_search_window_for_the_newest_gap_is_unbounded(self):
        repos = _repos({"MES": [_live_gap(9)]}, cross=[None])
        await _replay(repos)
        assert repos.prices.find_first_price_cross.call_args[0][3] is None

    @pytest.mark.asyncio
    async def test_replay_starts_at_the_csv_earliest_row(self):
        repos = _repos({"MES": []})
        start = _at(7) - timedelta(days=30)
        await _replay(repos, start=start)
        assert repos.alerts.get_gaps_from.call_args[0][1] == start
