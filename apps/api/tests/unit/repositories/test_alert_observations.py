"""The observed side of TV alert coverage.

The key is (source, ticker, tf, indicator). Every heartbeat carries
source='HEARTBEAT', so the plan's original (source, ticker, tf) key collapsed the
eight MNQ heartbeat indicators at tf='5' into one row — 20 prod rows down to 5.
`test_heartbeat_indicators_do_not_collapse` is that regression.
"""

from datetime import datetime, timedelta

import pytest
import pytz

from repositories.alert_observations import AlertObservationsRepository

_T0 = datetime(2026, 7, 9, 13, 35, tzinfo=pytz.UTC)


class TestRecord:
    @pytest.mark.asyncio
    async def test_records_an_observation(self, db):
        repo = AlertObservationsRepository(db)
        await repo.record(source="RVW", ticker="MNQ", seen_at=_T0, tf="5")

        row = await db.fetchrow("SELECT * FROM alert_observations WHERE source = 'RVW'")
        assert (row["ticker"], row["tf"], row["indicator"]) == ("MNQ", "5", "")
        assert row["last_seen_at"] == _T0

    @pytest.mark.asyncio
    async def test_heartbeat_indicators_do_not_collapse(self, db):
        """Eight MNQ indicators, one source, one tf. All eight must survive."""
        repo = AlertObservationsRepository(db)
        indicators = [
            "PB_FVG",
            "PB_LRC",
            "PB_NOTEWORTHY_CANDLES",
            "PB_PIVOT_REVERSAL",
            "PB_PIVOT_TRACKER",
            "PB_TREND_REGIME_CHANGE",
            "PB_VPL",
            "PB_WYCKOFF_SPRING_UPTHRUST",
        ]
        for name in indicators:
            await repo.record(source="HEARTBEAT", ticker="MNQ", seen_at=_T0, tf="5", indicator=name)

        rows = await db.fetch(
            "SELECT indicator FROM alert_observations WHERE source='HEARTBEAT' AND ticker='MNQ'"
        )
        assert sorted(r["indicator"] for r in rows) == sorted(indicators)

    @pytest.mark.asyncio
    async def test_same_source_on_two_timeframes_coexist(self, db):
        """The expected RVW-5m going STALE beside the observed RVW-15m as UNMONITORED.

        This pair is the single most legible thing the health tab can show, and it is
        only expressible because tf is in the key.
        """
        repo = AlertObservationsRepository(db)
        await repo.record(source="RVW", ticker="MNQ", seen_at=_T0, tf="5")
        await repo.record(source="RVW", ticker="MNQ", seen_at=_T0, tf="15")

        rows = await db.fetch("SELECT tf FROM alert_observations WHERE source='RVW'")
        assert sorted(r["tf"] for r in rows) == ["15", "5"]

    @pytest.mark.asyncio
    async def test_upsert_advances_last_seen(self, db):
        repo = AlertObservationsRepository(db)
        await repo.record(source="RVW", ticker="MNQ", seen_at=_T0, tf="5")
        await repo.record(source="RVW", ticker="MNQ", seen_at=_T0 + timedelta(minutes=5), tf="5")

        rows = await db.fetch("SELECT last_seen_at FROM alert_observations WHERE source='RVW'")
        assert len(rows) == 1
        assert rows[0]["last_seen_at"] == _T0 + timedelta(minutes=5)

    @pytest.mark.asyncio
    async def test_a_late_webhook_cannot_rewind_last_seen(self, db):
        """Webhooks arrive out of order under retry; freshness must be monotonic."""
        repo = AlertObservationsRepository(db)
        await repo.record(source="RVW", ticker="MNQ", seen_at=_T0, tf="5")
        await repo.record(source="RVW", ticker="MNQ", seen_at=_T0 - timedelta(hours=2), tf="5")

        row = await db.fetchrow("SELECT last_seen_at FROM alert_observations WHERE source='RVW'")
        assert row["last_seen_at"] == _T0

    @pytest.mark.asyncio
    async def test_missing_tf_keys_as_unknown(self, db):
        """Payloads predating chartTfLabel. Data, not a legacy code path."""
        repo = AlertObservationsRepository(db)
        await repo.record(source="KDL", ticker="MES", seen_at=_T0)

        row = await db.fetchrow("SELECT tf, indicator FROM alert_observations WHERE source='KDL'")
        assert (row["tf"], row["indicator"]) == ("unknown", "")

    @pytest.mark.asyncio
    async def test_source_is_normalized_to_upper(self, db):
        repo = AlertObservationsRepository(db)
        await repo.record(source="rvw", ticker="MNQ", seen_at=_T0, tf="5")

        row = await db.fetchrow("SELECT source FROM alert_observations")
        assert row["source"] == "RVW"


class TestAllObserved:
    @pytest.mark.asyncio
    async def test_returns_every_row_freshest_first(self, db):
        repo = AlertObservationsRepository(db)
        await repo.record(source="RVW", ticker="MNQ", seen_at=_T0, tf="5")
        await repo.record(source="VPL", ticker="MES", seen_at=_T0 + timedelta(minutes=1), tf="5")

        observed = await repo.all_observed()
        assert [o["source"] for o in observed] == ["VPL", "RVW"]

    @pytest.mark.asyncio
    async def test_empty_when_nothing_observed(self, db):
        assert await AlertObservationsRepository(db).all_observed() == []
