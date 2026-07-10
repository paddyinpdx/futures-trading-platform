"""TV alert coverage — EXPECTED vs observed.

Two things are pinned hard here, because both are silent when broken:

1. Staleness is gated on `is_market_open`. Without it this reports every source dead
   each weekend and through every CME maintenance halt.
2. Coverage reads `alert_observations`, never `levels`. A CSV backfill forges freshness
   in the data tables (MES 2DVW, 2026-07-09).
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from constants.coverage import COVERAGE_TICKERS, EXPECTED_SOURCE_MAX_AGE_MIN
from constants.market import PT_TZ
from services.coverage import _derive_status, _feed_expected, check_coverage


def _repos(rows):
    repos = MagicMock()
    repos.alert_observations.all_observed = AsyncMock(return_value=rows)
    return repos


def _obs(ticker, source, minutes_ago, tf="5"):
    return {
        "ticker": ticker,
        "source": source,
        "tf": tf,
        "indicator": "",
        "last_seen_at": datetime.now(timezone.utc) - timedelta(minutes=minutes_ago),
    }


class TestDeriveStatus:
    def test_a_closed_feed_is_never_stale(self):
        """The weekend/holiday/maintenance-halt guard. Age is irrelevant when shut."""
        assert _derive_status(feed_expected=False, age_min=99_999, max_age_min=20) == "feed_closed"

    def test_never_observed_is_not_stale(self):
        """Bootstrap: alert_observations is empty until this ships and a session runs.
        A source with no row must not read as dead on the first deploy."""
        assert _derive_status(feed_expected=True, age_min=None, max_age_min=20) == "never_seen"

    def test_fresh_is_ok(self):
        assert _derive_status(feed_expected=True, age_min=4.9, max_age_min=20) == "ok"

    def test_past_the_threshold_is_stale(self):
        assert _derive_status(feed_expected=True, age_min=20.1, max_age_min=20) == "stale"

    def test_exactly_at_the_threshold_is_still_ok(self):
        assert _derive_status(feed_expected=True, age_min=20.0, max_age_min=20) == "ok"


class TestCheckCoverage:
    @pytest.mark.asyncio
    async def test_returns_the_full_cross_product(self):
        """Nothing subsets it. A consumer that hand-picks its sources forgets one, and
        the dead source is silently omitted again — the bug this exists to prevent."""
        with patch("services.coverage.is_market_open", return_value=True):
            records = await check_coverage(_repos([]))

        assert len(records) == len(COVERAGE_TICKERS) * len(EXPECTED_SOURCE_MAX_AGE_MIN)
        assert {r.ticker for r in records} == set(COVERAGE_TICKERS)

    @pytest.mark.asyncio
    async def test_an_unobserved_expected_source_surfaces(self):
        """MES FVGNEW went dark for 64 days and nothing was watching that pair."""
        with patch("services.coverage.is_market_open", return_value=True):
            records = await check_coverage(_repos([_obs("MNQ", "FVGNEW", 5)]))

        mes_fvg = next(r for r in records if r.ticker == "MES" and r.source == "FVGNEW")
        assert mes_fvg.status == "never_seen"
        assert mes_fvg.last_seen_at is None

    @pytest.mark.asyncio
    async def test_a_stalled_per_bar_feed_goes_stale(self):
        """MES 2DVW, the 41-day blackout, caught at 35 minutes."""
        with patch("services.coverage.is_market_open", return_value=True):
            records = await check_coverage(_repos([_obs("MES", "2DVW", 40)]))

        rec = next(r for r in records if r.ticker == "MES" and r.source == "2DVW")
        assert rec.status == "stale"
        assert rec.max_age_min == 35

    @pytest.mark.asyncio
    async def test_the_market_gate_suppresses_everything_when_shut(self):
        with patch("services.coverage.is_market_open", return_value=False):
            records = await check_coverage(_repos([_obs("MES", "RVW", 10_000)]))

        assert {r.status for r in records} == {"feed_closed"}

    @pytest.mark.asyncio
    async def test_extended_hours_are_requested(self):
        """RTH-only would mark every overnight feed dead from 13:00 PT."""
        with patch("services.coverage.is_market_open", return_value=True) as gate:
            await check_coverage(_repos([]))

        assert gate.call_args.kwargs["allow_extended_hours"] is True

    @pytest.mark.asyncio
    async def test_heartbeat_observations_never_satisfy_an_expected_source(self):
        """alert_observations holds HEARTBEAT rows (source='HEARTBEAT', indicator='PB_RVW').
        Those must not be mistaken for an RVW observation — the indicator is not the source."""
        rows = [{**_obs("MNQ", "HEARTBEAT", 1), "indicator": "PB_RVW"}]
        with patch("services.coverage.is_market_open", return_value=True):
            records = await check_coverage(_repos(rows))

        assert "HEARTBEAT" not in {r.source for r in records}
        mnq_rvw = next(r for r in records if r.ticker == "MNQ" and r.source == "RVW")
        assert mnq_rvw.status == "never_seen"

    @pytest.mark.asyncio
    async def test_the_freshest_tf_wins_when_a_source_runs_on_two_charts(self):
        """TF is reported, never keyed on — a chart moved 5m->15m must not read as dead."""
        rows = [_obs("MNQ", "RVW", 2, tf="15"), _obs("MNQ", "RVW", 90, tf="5")]
        with patch("services.coverage.is_market_open", return_value=True):
            records = await check_coverage(_repos(rows))

        rec = next(r for r in records if r.ticker == "MNQ" and r.source == "RVW")
        assert (rec.tf, rec.status) == ("15", "ok")


class TestReopenGrace:
    """The real `is_market_open` at real PT wall-clock times — no mock.

    Prod: per-bar feeds fall silent at ~14:01 PT and resume ~15:05 (the 14:15-15:00 CME
    maintenance halt). Excluding the halt window is not enough, because age is wall-clock
    and does not reset at reopen. Without the grace, every per-bar source reads STALE for
    the five minutes after 15:00, every weekday, and again at the Sunday 15:00 reopen.
    """

    @staticmethod
    def _pt(y, m, d, hh, mm):
        return PT_TZ.localize(datetime(y, m, d, hh, mm))

    def test_open_mid_session(self):
        assert _feed_expected("MNQ", self._pt(2026, 7, 8, 10, 0)) is True

    def test_closed_during_the_maintenance_halt(self):
        assert _feed_expected("MNQ", self._pt(2026, 7, 8, 14, 30)) is False

    def test_still_suppressed_just_after_the_halt_lifts(self):
        """15:02 — market OPEN, newest observation 61 min old. Must not read stale."""
        assert _feed_expected("MNQ", self._pt(2026, 7, 8, 15, 2)) is False

    def test_evaluated_again_once_the_grace_has_elapsed(self):
        """15:30 — the feed has had ~25 min to emit a 5-minute bar."""
        assert _feed_expected("MNQ", self._pt(2026, 7, 8, 15, 30)) is True

    def test_suppressed_at_the_sunday_reopen(self):
        """Globex reopens Sun 15:00 PT; last observation is Friday's."""
        assert _feed_expected("MNQ", self._pt(2026, 7, 12, 15, 5)) is False

    def test_open_sunday_evening_once_settled(self):
        assert _feed_expected("MNQ", self._pt(2026, 7, 12, 16, 0)) is True

    def test_closed_all_saturday(self):
        assert _feed_expected("MNQ", self._pt(2026, 7, 11, 10, 0)) is False

    def test_closed_after_the_friday_close(self):
        assert _feed_expected("MNQ", self._pt(2026, 7, 10, 17, 30)) is False


class TestThresholds:
    def test_session_and_event_sources_survive_a_holiday_weekend(self):
        """Age is wall-clock, not open-market time. Friday 15:00 PT to a holiday
        Tuesday 06:35 PT is 87.6h; a threshold under that pages on Tuesday morning."""
        holiday_weekend_min = 87.6 * 60
        for source in ("KDL", "FVGNEW"):
            assert EXPECTED_SOURCE_MAX_AGE_MIN[source] > holiday_weekend_min, source

    def test_per_bar_sources_trip_well_inside_a_session(self):
        """The fast tripwire. Anything over an hour would miss a chart pulled mid-session."""
        for source in ("RVW", "VPL", "2DVW", "RSIDIR", "TRCDIR"):
            assert EXPECTED_SOURCE_MAX_AGE_MIN[source] <= 35, source
