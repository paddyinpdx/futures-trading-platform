"""
The additive backfill's "does the live feed already cover this row?" probe.

Every series goes in ONE statement, each row carrying its own tolerance as a column.
The per-series loop it replaced issued one round trip per (ticker, source, name) —
18 for an RVW export, doubled by the preview — behind the same HTTP timeout that a
180,000-row insert had already tripped once (commit 67bc3aaa).
"""

from datetime import datetime, timedelta, timezone

import pytest

from repositories.levels import CoverageProbe, LevelRepository

BASE = datetime(2026, 6, 15, 14, 30, tzinfo=timezone.utc)


async def _live(db, ticker: str, source: str, name: str, ts: datetime) -> None:
    await db.execute(
        """
        INSERT INTO levels (ticker, name, price, source, created_at)
        VALUES ($1, $2, 100.0, $3, $4)
        """,
        ticker,
        name,
        source,
        ts,
    )


def _probe(idx: int, name: str, ts: datetime, tol_s: float, source: str = "RVW") -> CoverageProbe:
    return CoverageProbe(idx, "MNQ", source, name, ts, tol_s)


class TestFindRowsCoveredByLiveData:
    @pytest.mark.asyncio
    async def test_empty_probes_short_circuits(self, db):
        assert await LevelRepository(db).find_rows_covered_by_live_data([]) == set()

    @pytest.mark.asyncio
    async def test_row_inside_tolerance_is_covered(self, db):
        await _live(db, "MNQ", "RVW", "rvw_d", BASE + timedelta(seconds=30))

        covered = await LevelRepository(db).find_rows_covered_by_live_data(
            [_probe(0, "rvw_d", BASE, 60.0)]
        )
        assert covered == {0}

    @pytest.mark.asyncio
    async def test_row_outside_tolerance_falls_in_a_hole(self, db):
        await _live(db, "MNQ", "RVW", "rvw_d", BASE + timedelta(seconds=120))

        covered = await LevelRepository(db).find_rows_covered_by_live_data(
            [_probe(0, "rvw_d", BASE, 60.0)]
        )
        assert covered == set()

    @pytest.mark.asyncio
    async def test_each_series_uses_its_own_tolerance(self, db):
        """The point of the collapse: a 10m series and a 5m series in one statement.

        One live row sits 90s from both probes. The wide-tolerance series covers it;
        the narrow one does not. A single global tolerance would get one of them wrong.
        """
        await _live(db, "MNQ", "RVW", "wide", BASE + timedelta(seconds=90))
        await _live(db, "MNQ", "RVW", "narrow", BASE + timedelta(seconds=90))

        covered = await LevelRepository(db).find_rows_covered_by_live_data(
            [
                _probe(0, "wide", BASE, 300.0),
                _probe(1, "narrow", BASE, 60.0),
            ]
        )
        assert covered == {0}

    @pytest.mark.asyncio
    async def test_matches_on_name_not_just_ticker_and_source(self, db):
        await _live(db, "MNQ", "RVW", "rvw_d", BASE)

        covered = await LevelRepository(db).find_rows_covered_by_live_data(
            [_probe(0, "rvw_d", BASE, 60.0), _probe(1, "rvw_w", BASE, 60.0)]
        )
        assert covered == {0}, "a sibling name in the same source must not claim coverage"

    @pytest.mark.asyncio
    async def test_matches_on_source(self, db):
        await _live(db, "MNQ", "RVW", "shared", BASE)

        covered = await LevelRepository(db).find_rows_covered_by_live_data(
            [_probe(0, "shared", BASE, 60.0, source="RVW"), _probe(1, "shared", BASE, 60.0, "2DVW")]
        )
        assert covered == {0}

    @pytest.mark.asyncio
    async def test_matches_on_ticker(self, db):
        await _live(db, "MNQ", "RVW", "rvw_d", BASE)
        probes = [
            CoverageProbe(0, "MNQ", "RVW", "rvw_d", BASE, 60.0),
            CoverageProbe(1, "MES", "RVW", "rvw_d", BASE, 60.0),
        ]
        assert await LevelRepository(db).find_rows_covered_by_live_data(probes) == {0}

    @pytest.mark.asyncio
    async def test_replaced_rows_do_not_provide_coverage(self, db):
        """A soft-replaced row is not live data; the CSV row belongs in that hole."""
        bid = await db.fetchval(
            """
            INSERT INTO backfill_history (ticker, source, data_range_start, data_range_end)
            VALUES ('MNQ', 'RVW', '2026-06-01', '2026-06-30') RETURNING id
            """
        )
        await db.execute(
            """
            INSERT INTO levels (ticker, name, price, source, created_at, replaced_by_backfill_id)
            VALUES ('MNQ', 'rvw_d', 100.0, 'RVW', $1, $2)
            """,
            BASE,
            bid,
        )

        covered = await LevelRepository(db).find_rows_covered_by_live_data(
            [_probe(0, "rvw_d", BASE, 60.0)]
        )
        assert covered == set()

    @pytest.mark.asyncio
    async def test_row_idx_is_echoed_not_recomputed(self, db):
        """Probes carry the caller's row index; order and gaps in it must survive."""
        await _live(db, "MNQ", "RVW", "rvw_d", BASE)

        covered = await LevelRepository(db).find_rows_covered_by_live_data(
            [_probe(7, "rvw_d", BASE, 60.0), _probe(2, "absent", BASE, 60.0)]
        )
        assert covered == {7}
