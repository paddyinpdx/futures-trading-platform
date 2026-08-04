"""Unified TV alert coverage — the registry (EXPECTED) vs `alert_observations`.

Pinned hard, because each is silent when broken:

1. Coverage reads `alert_observations`, never `levels` — a CSV backfill forges freshness
   in the data tables (MES 2DVW, 2026-07-09).
2. Staleness is gated on `is_market_open`; without it every source reads dead each
   weekend and through every CME maintenance halt.
3. The three attestation modes resolve differently: scheduled on its own age, inherited
   off its sibling, heartbeat off the daily ping.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from constants.coverage import REGISTRY, heartbeat_wire_token
from constants.market import PT_TZ
from services.coverage import (
    _feed_state,
    _heartbeat_status,
    _most_recent_heartbeat_due,
    _scheduled_status,
    _verdict,
    check_coverage,
)


def _pt(hh, mm, *, y=2026, m=7, d=14):
    """Default date is 2026-07-14, a plain Tuesday (no holiday, no half-day)."""
    return PT_TZ.localize(datetime(y, m, d, hh, mm))


def _repos(rows, notify_overrides=None):
    repos = MagicMock()
    repos.alert_observations.all_observed = AsyncMock(return_value=rows)
    repos.system_settings.get = AsyncMock(return_value=notify_overrides or {})
    return repos


def _obs(ticker, source, minutes_ago, indicator="", tf="5"):
    return {
        "ticker": ticker,
        "source": source,
        "tf": tf,
        "indicator": indicator,
        "last_seen_at": datetime.now(timezone.utc) - timedelta(minutes=minutes_ago),
    }


def _rec(records, alert, ticker):
    return next(r for r in records if r.alert == alert and r.ticker == ticker)


@pytest.mark.parametrize(
    ("ticker", "at", "expected"),
    [
        ("SPX", _pt(10, 0), "open"),
        ("SPX", _pt(3, 0), "closed"),
        # The bug: SPX is a stock, so its only session IS RTH and every 06:30 open is a
        # reopen. Folding the grace into `closed` said "market closed" with the market open.
        ("SPX", _pt(6, 46), "warming"),
        ("SPX", _pt(6, 56), "open"),  # past REOPEN_GRACE_MIN
        # MNQ takes the Globex branch, so the RTH open is not a reopen for it at all.
        ("MNQ", _pt(6, 46), "open"),
        # 15:02 PT, two minutes after the CME halt lifts — the case the grace was written for.
        ("MNQ", _pt(15, 2), "warming"),
    ],
)
def test_feed_state(ticker, at, expected):
    """Real `is_market_open` — no patching."""
    assert _feed_state(ticker, at) == expected


@pytest.mark.parametrize(
    ("feed", "observed", "fresh", "expected"),
    [
        ("closed", True, False, "feed_closed"),
        ("closed", True, True, "feed_closed"),
        ("open", False, False, "never_seen"),
        ("open", True, True, "ok"),
        ("open", True, False, "stale"),
        # The grace forbids the stale call — the sidecar pages on stale, and after a reopen
        # the source has not had a chance to emit yet.
        ("warming", True, False, "warming_up"),
        ("warming", False, False, "warming_up"),
        # ...but it suppresses only the bad verdict: an emitting source is plainly alive.
        ("warming", True, True, "ok"),
    ],
)
def test_verdict(feed, observed, fresh, expected):
    assert _verdict(feed, observed=observed, fresh=fresh) == expected


class TestScheduledStatus:
    """Only the freshness rule — the verdict machine is covered by `test_verdict`."""

    def test_never_observed_is_not_stale(self):
        assert _scheduled_status("open", None, 20) == "never_seen"

    def test_fresh_is_ok(self):
        assert _scheduled_status("open", 4.9, 20) == "ok"

    def test_past_the_threshold_is_stale(self):
        assert _scheduled_status("open", 20.1, 20) == "stale"

    def test_exactly_at_the_threshold_is_still_ok(self):
        assert _scheduled_status("open", 20.0, 20) == "ok"


class TestHeartbeatStatus:
    """Only the heartbeat-due rule — the verdict machine is covered by `test_verdict`."""

    def test_never_seen_when_no_ping(self):
        assert _heartbeat_status("open", None, _pt(10, 0, d=8), "06:35") == "never_seen"

    def test_todays_ping_is_ok(self):
        seen = _pt(6, 35, d=8).astimezone(timezone.utc)
        assert _heartbeat_status("open", seen, _pt(10, 0, d=8), "06:35") == "ok"

    def test_a_beat_arriving_a_few_minutes_early_is_ok(self):
        """PB_FVG lands ~06:33, before the 5m 06:35 confirm. Zero-tolerance false-STALEd it."""
        seen = _pt(6, 33, d=8).astimezone(timezone.utc)
        assert _heartbeat_status("open", seen, _pt(11, 41, d=8), "06:35") == "ok"

    def test_missing_todays_ping_is_stale(self):
        """10:00 Wed, newest ping is yesterday's — today's 06:35 fire never landed."""
        seen = _pt(6, 35, d=7).astimezone(timezone.utc)
        assert _heartbeat_status("open", seen, _pt(10, 0, d=8), "06:35") == "stale"

    def test_before_todays_fire_yesterdays_ping_is_ok(self):
        """03:00 Wed (ON session): today's 06:35 isn't due yet, so yesterday's ping holds."""
        seen = _pt(6, 35, d=7).astimezone(timezone.utc)
        assert _heartbeat_status("open", seen, _pt(3, 0, d=8), "06:35") == "ok"

    def test_monday_predawn_anchors_to_friday_not_the_weekend(self):
        """02:00 Mon: heartbeat not due till 06:35; the anchor must skip back to Friday."""
        due = _most_recent_heartbeat_due(_pt(2, 0, d=13), "06:35")
        assert due.date() == datetime(2026, 7, 10).date()  # Friday


class TestCheckCoverage:
    @pytest.mark.asyncio
    async def test_one_record_per_alert_ticker_across_the_registry(self):
        with patch("services.coverage.is_market_open", return_value=True):
            records = await check_coverage(_repos([]))

        expected = sum(len(spec.tickers) for spec in REGISTRY)
        assert len(records) == expected

    @pytest.mark.asyncio
    async def test_both_futures_tickers_carry_the_same_registry(self):
        with patch("services.coverage.is_market_open", return_value=True):
            records = await check_coverage(_repos([]))

        mnq = {r.alert for r in records if r.ticker == "MNQ"}
        mes = {r.alert for r in records if r.ticker == "MES"}
        assert mnq == mes

    @pytest.mark.asyncio
    async def test_a_scheduled_feed_goes_stale_on_its_own_age(self):
        with patch("services.coverage.is_market_open", return_value=True):
            records = await check_coverage(_repos([_obs("MES", "MA", 400)]))

        assert _rec(records, "MA", "MES").status == "stale"
        assert _rec(records, "MA", "MNQ").status == "never_seen"

    @pytest.mark.asyncio
    async def test_the_freshest_tf_wins_when_a_source_runs_on_two_charts(self):
        rows = [_obs("MNQ", "MA", 100, tf="15"), _obs("MNQ", "MA", 400, tf="5")]
        with patch("services.coverage.is_market_open", return_value=True):
            records = await check_coverage(_repos(rows))

        assert _rec(records, "MA", "MNQ").status == "ok"

    @pytest.mark.asyncio
    async def test_an_inherited_alert_mirrors_its_scheduled_sibling(self):
        """EMAX5 rides MA: MA stale -> EMAX5 stale, though EMAX5 itself never fired."""
        with patch("services.coverage.is_market_open", return_value=True):
            records = await check_coverage(_repos([_obs("MNQ", "MA", 400)]))

        assert _rec(records, "MA", "MNQ").status == "stale"
        emax5 = _rec(records, "EMAX5", "MNQ")
        assert emax5.status == "stale"
        assert emax5.last_seen_at is None  # its own silence is normal

    @pytest.mark.asyncio
    async def test_a_heartbeat_alert_rides_its_indicators_ping_not_its_own_arrival(self):
        """FVGREV never fired, but fvg's heartbeat is fresh -> ok, not never_seen."""
        rows = [{**_obs("MNQ", "HEARTBEAT", 1, indicator="PB_FVG")}]
        with patch("services.coverage.is_market_open", return_value=True):
            records = await check_coverage(_repos(rows))

        assert _rec(records, "FVGREV", "MNQ").status == "ok"

    @pytest.mark.asyncio
    async def test_a_fresh_event_keeps_a_heartbeat_alert_alive_despite_a_dead_ping(self):
        """2026-07-10: pivot-tracker's daily ping stopped, but it kept firing HREV. An
        indicator emitting real alerts today is alive — event arrival pools with the ping."""
        rows = [
            {**_obs("MNQ", "HEARTBEAT", 1_800, indicator="PB_PIVOT_TRACKER")},  # yesterday's ping
            _obs("MNQ", "HREV", 30),  # but it fired an event 30m ago
        ]
        with patch("services.coverage.is_market_open", return_value=True):
            records = await check_coverage(_repos(rows))

        assert _rec(records, "HREV", "MNQ").status == "ok"
        assert _rec(records, "3HL/3LH", "MNQ").status == "ok"  # same chart, pooled

    @pytest.mark.asyncio
    async def test_a_heartbeat_observation_never_satisfies_a_scheduled_source(self):
        """source='HEARTBEAT' rows key on the wire token; they are not MA arrivals."""
        rows = [{**_obs("MNQ", "HEARTBEAT", 1, indicator="PB_MA")}]
        with patch("services.coverage.is_market_open", return_value=True):
            records = await check_coverage(_repos(rows))

        assert _rec(records, "MA", "MNQ").status == "never_seen"

    @pytest.mark.asyncio
    async def test_the_market_gate_suppresses_everything_when_shut(self):
        with patch("services.coverage.is_market_open", return_value=False):
            records = await check_coverage(_repos([_obs("MES", "MA", 10_000)]))

        assert {r.status for r in records if r.attestation != "heartbeat"} == {"feed_closed"}

    @pytest.mark.asyncio
    async def test_extended_hours_are_requested(self):
        with patch("services.coverage.is_market_open", return_value=True) as gate:
            await check_coverage(_repos([]))

        assert gate.call_args.kwargs["allow_extended_hours"] is True


class TestNotifyOverrides:
    @pytest.mark.asyncio
    async def test_notify_defaults_true_when_no_override(self):
        with patch("services.coverage.is_market_open", return_value=True):
            records = await check_coverage(_repos([]))

        assert all(r.notify for r in records)

    @pytest.mark.asyncio
    async def test_a_mute_is_scoped_to_one_alert_ticker_pair(self):
        """The override is keyed by notify_key(alert, ticker), so muting KDL|MNQ leaves
        KDL|MES — and every other pair — still paging."""
        with patch("services.coverage.is_market_open", return_value=True):
            records = await check_coverage(_repos([], notify_overrides={"KDL|MNQ": False}))

        assert not _rec(records, "KDL", "MNQ").notify
        assert _rec(records, "KDL", "MES").notify
        assert all(r.notify for r in records if (r.alert, r.ticker) != ("KDL", "MNQ"))


class TestThresholds:
    def test_the_session_source_survives_a_holiday_weekend(self):
        """KDL is per-session. Friday 15:00 PT to a holiday Tuesday 06:35 PT is 87.6h;
        a threshold under that pages Tuesday morning."""
        kdl = next(s for s in REGISTRY if s.alert == "KDL")
        assert kdl.max_age_min is not None and kdl.max_age_min > 87.6 * 60

    def test_the_4h_source_clears_its_own_cadence(self):
        """moving-averages re-emits on timeframe.change('240'), so MA arrives every 4h.
        A threshold at or under 240m would flag a perfectly healthy feed between emissions.
        (The per-bar sources this used to cover — RVW/VPL/2DVW/RSIDIR/TRCDIR — were retired
        2026-07-21 with the price feed.)"""
        ma = next(s for s in REGISTRY if s.alert == "MA")
        assert ma.max_age_min is not None and ma.max_age_min > 240

    def test_no_event_driven_alert_carries_a_freshness_threshold(self):
        """Event-driven alerts (heartbeat/inherited) must have no max_age — their silence
        is normal, so a freshness threshold would false-alarm every quiet regime."""
        for spec in REGISTRY:
            if spec.attestation != "scheduled":
                assert spec.max_age_min is None, spec.alert


class TestRegistryReferentialIntegrity:
    """Both cross-references resolve, or the alert silently reads never_seen forever
    (un-paged) — the exact dead-alert failure the whole subsystem exists to prevent,
    relocated to the registry-config path. This is what E21TAG-inherits-MA-on-SPX hit."""

    def test_every_inherited_alert_has_a_scheduled_sibling_covering_its_tickers(self):
        by_alert = {s.alert: s for s in REGISTRY if s.attestation == "scheduled"}
        for spec in REGISTRY:
            if spec.attestation != "inherited":
                continue
            sibling = by_alert.get(spec.inherits or "")
            assert sibling is not None, f"{spec.alert} inherits missing scheduled {spec.inherits}"
            missing = spec.tickers - sibling.tickers
            assert not missing, f"{spec.alert} inherits {spec.inherits}, unregistered on {missing}"

    def test_every_heartbeat_indicator_has_a_wire_token(self):
        for spec in REGISTRY:
            if spec.attestation == "heartbeat":
                assert heartbeat_wire_token(spec.indicator) is not None, spec.indicator
