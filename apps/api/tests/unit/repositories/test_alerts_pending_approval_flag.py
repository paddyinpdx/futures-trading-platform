"""Repo + response-model round-trip for the AR / pending-entry alert flags.

Pins three things that have to stay in sync, end-to-end, to render the
"⚠ Trade (AR)" and "Trade (Pending)" badges on the Alerts page:

  1. The repo SQL emits `pending_approval` + `pending_entry` booleans
     alongside `traded`.
  2. The router formatter passes them through with the right field names.
  3. The `TradeAlertItem` Pydantic response model accepts the new fields.

The third point regressed once already (extra="forbid" rejected the new
field at response-validation time). This test exists specifically to
prevent that class of bug from recurring.

Uses the `db` testcontainer fixture — fast and isolated, no Docker stack
or profile filtering to fight.
"""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest

from repositories.alerts import AlertRepository
from routers.alerts import _format_trade_alert
from schemas.responses import TradeAlertItem


async def _insert_alert_with_qual_and_trade(db, *, trade_status: str):
    """Insert a trade_alert + qualification + linked trade with the given status.
    Returns the alert UUID."""
    alert_id = uuid4()
    qual_id = uuid4()
    trade_id = uuid4()
    await db.execute(
        """
        INSERT INTO trade_alerts (
          id, created_at, ticker, source, bias, price,
          tv_alert_message, alert_tvid, zone_tvid
        ) VALUES ($1, NOW(), 'MNQ', 'FVGREV', 'bullish', 21450.00,
                  'FVGREV|MNQ|bullish|21450|UT_AR', 'AR0001', 'ZN0001')
        """,
        alert_id,
    )
    await db.execute(
        """
        INSERT INTO trade_alert_qualifications (
          id, trade_alert_id, qualification_details, created_at
        ) VALUES ($1, $2, '{"action":"trade","tags":[]}'::jsonb, NOW())
        """,
        qual_id,
        alert_id,
    )
    await db.execute(
        """
        INSERT INTO keryx_trades (
          id, opened_at, ticker, direction, entry_price, status,
          trading_account, initial_quantity, remaining_quantity,
          trade_alert_qualification_id
        ) VALUES ($1, NOW(), 'MNQ', 'long', $3, $4, 'TestAR',
                  1, 1, $2)
        """,
        trade_id,
        qual_id,
        Decimal("21450.00"),
        trade_status,
    )
    return alert_id


class TestAlertPendingApprovalRoundTrip:
    @pytest.mark.asyncio
    async def test_repo_emits_pending_approval_true_for_linked_pa_trade(self, db):
        alert_id = await _insert_alert_with_qual_and_trade(db, trade_status="pending_approval")
        repo = AlertRepository(db)
        rows = await repo.get_trade_alerts(limit=100, offset=0)
        ours = [r for r in rows if str(r["id"]) == str(alert_id)]
        assert len(ours) == 1, f"alert {alert_id} not in repo result (got {len(rows)} rows)"
        row = ours[0]
        assert row["pending_approval"] is True, (
            f"repo SQL must set pending_approval=True for linked pending_approval trade; "
            f"got {row.get('pending_approval')!r}"
        )
        # And traded must be False (status='pending_approval' isn't in the open/closed set).
        assert row["traded"] is False, (
            f"traded must be False when only linked trade is pending_approval; "
            f"got {row.get('traded')!r}"
        )

    @pytest.mark.asyncio
    async def test_repo_emits_pending_entry_true_for_linked_pending_trade(self, db):
        alert_id = await _insert_alert_with_qual_and_trade(db, trade_status="pending")
        repo = AlertRepository(db)
        rows = await repo.get_trade_alerts(limit=100, offset=0)
        ours = [r for r in rows if str(r["id"]) == str(alert_id)]
        assert len(ours) == 1, f"alert {alert_id} not in repo result (got {len(rows)} rows)"
        row = ours[0]
        assert row["pending_entry"] is True, (
            f"repo SQL must set pending_entry=True for linked pending (resting LMT) trade; "
            f"got {row.get('pending_entry')!r}"
        )
        # A resting entry is neither traded (open/closed) nor pending_approval.
        assert row["traded"] is False
        assert row["pending_approval"] is False

    @pytest.mark.asyncio
    async def test_repo_emits_pending_approval_false_for_linked_open_trade(self, db):
        alert_id = await _insert_alert_with_qual_and_trade(db, trade_status="open")
        repo = AlertRepository(db)
        rows = await repo.get_trade_alerts(limit=100, offset=0)
        ours = [r for r in rows if str(r["id"]) == str(alert_id)]
        assert len(ours) == 1
        row = ours[0]
        assert row["pending_approval"] is False
        assert row["traded"] is True

    @pytest.mark.asyncio
    async def test_repo_emits_pending_approval_false_when_no_linked_trade(self, db):
        # Alert + qualification but no trade row.
        alert_id = uuid4()
        qual_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alerts (id, created_at, ticker, source, bias, price, tv_alert_message)
            VALUES ($1, NOW(), 'MNQ', 'FVGREV', 'bullish', 21450.00, 'FVGREV|MNQ|bullish|21450|UT_AR_NOTRADE')
            """,
            alert_id,
        )
        await db.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, qualification_details, created_at)
            VALUES ($1, $2, '{"action":"trade"}'::jsonb, NOW())
            """,
            qual_id,
            alert_id,
        )

        repo = AlertRepository(db)
        rows = await repo.get_trade_alerts(limit=100, offset=0)
        ours = [r for r in rows if str(r["id"]) == str(alert_id)]
        assert len(ours) == 1
        assert ours[0]["pending_approval"] is False
        assert ours[0]["traded"] is False

    @pytest.mark.asyncio
    async def test_format_and_pydantic_round_trip_with_pending_approval(self, db):
        """The whole pipe: repo row → _format_trade_alert → TradeAlertItem(**dict).

        Pydantic with extra="forbid" will reject the response with a 500-class
        failure if `pending_approval` (or any other emitted field) isn't on the
        model. This test asserts the model accepts the formatted dict.
        """
        alert_id = await _insert_alert_with_qual_and_trade(db, trade_status="pending_approval")
        repo = AlertRepository(db)
        rows = await repo.get_trade_alerts(limit=100, offset=0)
        ours = [r for r in rows if str(r["id"]) == str(alert_id)]
        assert len(ours) == 1
        formatted = _format_trade_alert(dict(ours[0]))

        # The model accepts the dict (no ValidationError from extra="forbid")
        # AND the AR flag survives serialization.
        item = TradeAlertItem(**formatted)
        assert item.pending_approval is True, (
            f"TradeAlertItem.pending_approval must round-trip from repo through formatter; "
            f"got {item.pending_approval!r}"
        )
        assert item.has_trade is False
        assert item.pending_entry is False

    @pytest.mark.asyncio
    async def test_format_and_pydantic_round_trip_with_pending_entry(self, db):
        """Same extra="forbid" guard for the resting-LMT 'pending' status."""
        alert_id = await _insert_alert_with_qual_and_trade(db, trade_status="pending")
        repo = AlertRepository(db)
        rows = await repo.get_trade_alerts(limit=100, offset=0)
        ours = [r for r in rows if str(r["id"]) == str(alert_id)]
        assert len(ours) == 1
        formatted = _format_trade_alert(dict(ours[0]))

        item = TradeAlertItem(**formatted)
        assert item.pending_entry is True, (
            f"TradeAlertItem.pending_entry must round-trip from repo through formatter; "
            f"got {item.pending_entry!r}"
        )
        assert item.pending_approval is False
        assert item.has_trade is False
