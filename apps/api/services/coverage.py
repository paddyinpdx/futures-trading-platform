"""Derive TV alert coverage: the unified registry (EXPECTED) vs `alert_observations`.

Reads `alert_observations` — never `levels`/`zones`/`directional_states`. That
distinction is the whole point: **a backfill is indistinguishable from live traffic in
the data tables.** There is no provenance column; `replaced_by_backfill_id` marks rows a
backfill *replaced*, not rows it *inserted*. MES `2DVW` is the proof — its last live row
is 2026-05-29, but a CSV backfill on 2026-07-09 laid down rows dated through 07-09, so
`MAX(created_at) FROM levels` would read it fresh after 41 days of silence.
`alert_observations` is written only from the alert hot path, at *arrival* time; it
cannot be backfilled.

One record per (alert, ticker) across the whole registry. Each alert is attested one of
three ways (see `constants/coverage.SourceSpec`):

- **scheduled** — its own arrival age vs `max_age_min`, gated on `_feed_state`.
- **inherited** — mirrors its scheduled sibling's status; its own silence is normal.
- **heartbeat** — the indicator's daily ping OR any event it emits (whichever is
  freshest), judged against the most recent expected fire (weekend-skipping), gated on
  `_feed_state`. An indicator firing real alerts today is alive even if its ping
  went missing (2026-07-10 pivot-tracker/noteworthy).

**Advisory endpoint, but the sidecar pages off `stale`.** `/coverage` itself carries no
top-level status; `apps/health/main.py` polls it and fires TTS + a P1 push once per
stale (alert, ticker). Inherited rows never page — they only ever mirror their sibling,
so paging them would double every real failure.
"""

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from typing import Literal

from constants.coverage import (
    HEARTBEAT_GRACE_MIN,
    NOTIFY_SETTINGS_KEY,
    REGISTRY,
    REOPEN_GRACE_MIN,
    TICKER_UNIVERSE,
    heartbeat_event_tokens,
    heartbeat_fire_pt,
    heartbeat_wire_token,
    notify_key,
)
from constants.market import PT_TZ
from repositories import Repositories
from utils.instruments import is_market_open
from utils.time import to_pt

CoverageStatus = Literal["ok", "stale", "never_seen", "feed_closed", "warming_up"]

FeedState = Literal["closed", "warming", "open"]


def _feed_state(ticker: str, now: datetime) -> FeedState:
    """Is the feed expected — and has it been expected long enough to judge staleness?

    `is_market_open(now)` alone is not enough to call a source STALE: age is wall-clock, so
    at 15:02 PT — two minutes after the CME maintenance halt lifts — the newest observation
    is 61 minutes old while the market reads OPEN, and every per-bar source would flash
    STALE until the first post-reopen bar. `warming` is that window: open, but nothing has
    had a chance to arrive yet. Same shape at the Sunday 15:00 PT reopen.

    `warming` is not folded into `closed` because SPX's only session IS RTH (it is a stock,
    so `allow_extended_hours` does not apply) — every 06:30 PT open is a reopen for it, so
    the grace window read "market closed" for the first 25 min of every SPX session.

    **Known limitation:** `is_market_open(..., allow_extended_hours=True)` does no holiday
    gating, so on a full-closure day every futures source reads STALE. The health sidecar
    wraps the notify path in its own `is_market_open` gate, so this does not page on
    holidays; the UI just shows red.
    """
    if not is_market_open(ticker, now, allow_extended_hours=True):
        return "closed"
    reopened = is_market_open(
        ticker, now - timedelta(minutes=REOPEN_GRACE_MIN), allow_extended_hours=True
    )
    return "open" if reopened else "warming"


def _most_recent_heartbeat_due(now_pt: datetime, fire_pt: str) -> datetime:
    """The floor a fresh heartbeat must clear: the most recent PT weekday fire, minus grace.

    Two roles for `HEARTBEAT_GRACE_MIN`. Today's beat is not *required* until `fire+grace`
    (before that, yesterday's still counts) — so a chart hasn't false-STALEd during the
    minutes before its beat lands. And the returned floor is `fire-grace`, so a beat that
    arrives a little early (PB_FVG at 06:33 vs the 06:35 confirm) still clears it. Skips
    weekends: at 02:00 PT Monday the beat isn't due till morning, so the floor is Friday's.
    """
    grace = timedelta(minutes=HEARTBEAT_GRACE_MIN)
    hh, mm = (int(x) for x in fire_pt.split(":"))
    fire_time = time(hh, mm)
    d = now_pt.date()
    if now_pt < PT_TZ.localize(datetime.combine(d, fire_time)) + grace:
        d -= timedelta(days=1)
    while d.weekday() >= 5:  # Sat/Sun never fire
        d -= timedelta(days=1)
    return PT_TZ.localize(datetime.combine(d, fire_time)) - grace


@dataclass(frozen=True)
class CoverageRecord:
    alert: str
    description: str
    indicator: str
    chart_tf: str
    ticker: str
    attestation: str
    last_seen_at: datetime | None
    age_min: float | None
    max_age_min: int | None
    inherits: str | None
    status: CoverageStatus
    # Per-(alert, ticker) operator switch: False = "don't page me about this alert on this
    # ticker" (see NOTIFY_SETTINGS_KEY). The record carries it so the sidecar and UI both
    # read it from one fetch.
    notify: bool


def _verdict(feed: FeedState, *, observed: bool, fresh: bool) -> CoverageStatus:
    """The whole status machine. Both attestation modes differ only in their freshness rule.

    `warming` outranks stale/never_seen: inside the reopen grace the source has not had a
    chance to emit, and the sidecar pages on `stale`. Freshness still outranks `warming` —
    a source that HAS emitted is plainly alive, so the grace suppresses only the bad verdict.
    """
    if feed == "closed":
        return "feed_closed"
    if fresh:
        return "ok"
    if feed == "warming":
        return "warming_up"
    return "stale" if observed else "never_seen"


def _scheduled_status(feed: FeedState, age_min: float | None, max_age_min: int) -> CoverageStatus:
    return _verdict(
        feed, observed=age_min is not None, fresh=age_min is not None and age_min <= max_age_min
    )


def _heartbeat_status(
    feed: FeedState, last_seen: datetime | None, now_pt: datetime, fire_pt: str
) -> CoverageStatus:
    fresh = last_seen is not None and to_pt(last_seen) >= _most_recent_heartbeat_due(
        now_pt, fire_pt
    )
    return _verdict(feed, observed=last_seen is not None, fresh=fresh)


async def check_coverage(repos: Repositories) -> list[CoverageRecord]:
    """One record per (alert, ticker) in the registry. Nothing subsets it.

    Returning the full set is deliberate: a consumer that hand-declares the alerts it
    cares about will forget one, and the dead alert is silently omitted again — the exact
    bug this exists to prevent.
    """
    observed = await repos.alert_observations.all_observed()
    # {notify_key(alert, ticker): bool}; absent pair defaults to notify ON. Only mutes stored.
    notify_overrides: dict[str, bool] = await repos.system_settings.get(NOTIFY_SETTINGS_KEY, {})

    # all_observed() is freshest-first, so the first hit per key wins. A source observed
    # on two chart TFs keeps the fresher; TF is never keyed on. Heartbeats key on the
    # wire token in `indicator` (source is the literal "HEARTBEAT" for every indicator).
    freshest_source: dict[tuple[str, str], datetime] = {}
    freshest_heartbeat: dict[tuple[str, str], datetime] = {}
    for row in observed:
        if row["source"] == "HEARTBEAT":
            token = row["indicator"]
            if token:
                freshest_heartbeat.setdefault((row["ticker"], token), row["last_seen_at"])
        else:
            freshest_source.setdefault((row["ticker"], row["source"]), row["last_seen_at"])

    now = datetime.now(timezone.utc)
    now_pt = to_pt(now)
    # _feed_state depends only on ticker (and the fixed `now`); compute once each.
    feed = {t: _feed_state(t, now) for t in TICKER_UNIVERSE}
    event_tokens = heartbeat_event_tokens()

    def _age(seen: datetime | None) -> float | None:
        return (now - seen).total_seconds() / 60 if seen else None

    def _heartbeat_liveness(indicator: str, ticker: str) -> datetime | None:
        """Freshest proof the indicator is alive: its ping or any event it emits."""
        wire = heartbeat_wire_token(indicator)
        ping = freshest_heartbeat.get((ticker, wire)) if wire else None
        candidates = [
            *([ping] if ping is not None else []),
            *(
                freshest_source[(ticker, tok)]
                for tok in event_tokens.get(indicator, frozenset())
                if (ticker, tok) in freshest_source
            ),
        ]
        return max(candidates, default=None)

    # Scheduled statuses first — inherited rows mirror them. Keep seen+age so the
    # records loop reads them back instead of re-deriving.
    scheduled: dict[tuple[str, str], tuple[CoverageStatus, datetime | None, float | None]] = {}
    for spec in REGISTRY:
        if spec.attestation != "scheduled":
            continue
        for ticker in spec.tickers:
            seen = freshest_source.get((ticker, spec.alert))
            age = _age(seen)
            assert spec.max_age_min is not None
            status = _scheduled_status(feed[ticker], age, spec.max_age_min)
            scheduled[(ticker, spec.alert)] = (status, seen, age)

    records: list[CoverageRecord] = []
    for spec in REGISTRY:
        for ticker in sorted(spec.tickers):
            if spec.attestation == "heartbeat":
                seen = _heartbeat_liveness(spec.indicator, ticker)
                age = _age(seen)
                status = _heartbeat_status(
                    feed[ticker], seen, now_pt, heartbeat_fire_pt(spec.chart_tf)
                )
            elif spec.attestation == "inherited":
                seen = freshest_source.get((ticker, spec.alert))
                age = _age(seen)
                sibling = scheduled.get((ticker, spec.inherits))  # type: ignore[arg-type]
                status = sibling[0] if sibling else "never_seen"
            else:
                status, seen, age = scheduled[(ticker, spec.alert)]

            records.append(
                CoverageRecord(
                    alert=spec.alert,
                    description=spec.description,
                    indicator=spec.indicator,
                    chart_tf=spec.chart_tf,
                    ticker=ticker,
                    attestation=spec.attestation,
                    last_seen_at=seen,
                    age_min=round(age, 1) if age is not None else None,
                    max_age_min=spec.max_age_min,
                    inherits=spec.inherits,
                    status=status,
                    notify=bool(notify_overrides.get(notify_key(spec.alert, ticker), True)),
                )
            )
    return records
