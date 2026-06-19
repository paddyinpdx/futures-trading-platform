"""Hardening tests: a failed offset capture during rollover detection is loud and
flagged for backfill, never silently dropped (the June-2026 bug).

When IBKR sees a contract switch but a price tick for one side is missing, the
offset can't be computed. The roll must still be recorded as detected, left with
offset_points NULL, annotated for backfill, and surfaced by get_active() with
needs_backfill=True.

Uses real PostgreSQL (testcontainers).
"""

from datetime import date

import pytest

import services.rollover_service as rollover_service
from repositories.contract_rollovers import ContractRolloverRepository
from services.rollover_service import detect_rollover

JUNE_ROLL = date(2026, 6, 15)


async def _insert_schedule_row(db) -> None:
    """Insert an undetected, offset-less June schedule row (as the migration pre-populates)."""
    await db.execute(
        """
        INSERT INTO contract_rollovers
            (ticker, roll_date, expiration_date, expiry_month, expiry_year)
        VALUES ('MNQ', $1, $1, 'M', 26)
        """,
        JUNE_ROLL,
    )


async def _june(db) -> dict:
    active = await ContractRolloverRepository(db).get_active("MNQ")
    rows = [r for r in active if r["roll_date"] == JUNE_ROLL]
    assert len(rows) == 1
    return rows[0]


@pytest.fixture(autouse=True)
async def _clean(db):
    await db.execute("DELETE FROM contract_rollovers")
    rollover_service._active_adjustments.clear()
    yield


class TestOffsetCaptureFailureFlagged:
    @pytest.mark.asyncio
    async def test_missing_price_leaves_null_offset_with_backfill_note(self, db):
        """Both prices None → detected, offset NULL, note flags backfill, surfaced
        with needs_backfill=True. This is the silent-NULL bug, now made loud."""
        await _insert_schedule_row(db)

        row_id = await detect_rollover(db, "MNQ", "MNQM6", "MNQU6", None, None)
        assert row_id is not None

        row = await db.fetchrow(
            "SELECT detected_at, offset_points, notes FROM contract_rollovers WHERE id = $1",
            row_id,
        )
        assert row["detected_at"] is not None  # recorded, not dropped
        assert row["offset_points"] is None  # capture failed
        assert "OFFSET CAPTURE FAILED" in row["notes"]  # actionable

        assert (await _june(db))["needs_backfill"] is True

    @pytest.mark.asyncio
    async def test_both_prices_present_captures_offset(self, db):
        """Sanity: with both prices, the offset is stored and not flagged."""
        await _insert_schedule_row(db)

        await detect_rollover(db, "MNQ", "MNQM6", "MNQU6", 24000.0, 24301.25)

        row = await _june(db)
        assert float(row["offset_points"]) == pytest.approx(301.25)
        assert "OFFSET CAPTURE FAILED" not in (row["notes"] or "")
        assert row["needs_backfill"] is False
