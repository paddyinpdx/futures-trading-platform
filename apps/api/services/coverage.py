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

- **scheduled** — its own arrival age vs `max_age_min`, gated on `_feed_expected`.
- **inherited** — mirrors its scheduled sibling's status; its own silence is normal.
- **heartbeat** — the indicator's daily ping OR any event it emits (whichever is
  freshest), judged against the most recent expected fire (weekend-skipping), gated on
  `_feed_expected`. An indicator firing real alerts today is alive even if its ping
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
    REGISTRY,
    REOPEN_GRACE_MIN,
    TICKER_UNIVERSE,
    heartbeat_event_tokens,
    heartbeat_fire_pt,
    heartbeat_wire_token,
)
from constants.market import PT_TZ
from repositories import Repositories
from utils.instruments import is_market_open
from utils.time import to_pt

CoverageStatus = Literal["ok", "stale", "never_seen", "feed_closed"]


def _feed_expected(ticker: str, now: datetime) -> bool:
    """True only when the feed has been expected continuously for the grace window.

    `is_market_open(now)` alone is not enough: age is wall-clock, so at 15:02 PT — two
    minutes after the CME maintenance halt lifts — the newest observation is 61 minutes
    old while the market reads OPEN, and every per-bar source would flash STALE until the
    first post-reopen bar. Requiring the market to have been open `REOPEN_GRACE_MIN` ago
    suppresses exactly that window. Same shape at the Sunday 15:00 PT reopen.

    **Known limitation:** `is_market_open(..., allow_extended_hours=True)` does no holiday
    gating, so on a full-closure day every source reads STALE. The health sidecar wraps
    the notify path in its own `is_market_open` gate, so this does not page on holidays;
    the UI just shows red.
    """
    return is_market_open(ticker, now, allow_extended_hours=True) and is_market_open(
        ticker, now - timedelta(minutes=REOPEN_GRACE_MIN), allow_extended_hours=True
    )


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


def _scheduled_status(
    feed_expected: bool, age_min: float | None, max_age_min: int
) -> CoverageStatus:
    if not feed_expected:
        return "feed_closed"
    if age_min is None:
        return "never_seen"
    return "stale" if age_min > max_age_min else "ok"


def _heartbeat_status(
    feed_expected: bool, last_seen: datetime | None, now_pt: datetime, fire_pt: str
) -> CoverageStatus:
    if not feed_expected:
        return "feed_closed"
    if last_seen is None:
        return "never_seen"
    return "ok" if to_pt(last_seen) >= _most_recent_heartbeat_due(now_pt, fire_pt) else "stale"


async def check_coverage(repos: Repositories) -> list[CoverageRecord]:
    """One record per (alert, ticker) in the registry. Nothing subsets it.

    Returning the full set is deliberate: a consumer that hand-declares the alerts it
    cares about will forget one, and the dead alert is silently omitted again — the exact
    bug this exists to prevent.
    """
    observed = await repos.alert_observations.all_observed()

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
    # _feed_expected depends only on ticker (and the fixed `now`); compute once each.
    feed_open = {t: _feed_expected(t, now) for t in TICKER_UNIVERSE}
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
            status = _scheduled_status(feed_open[ticker], age, spec.max_age_min)
            scheduled[(ticker, spec.alert)] = (status, seen, age)

    records: list[CoverageRecord] = []
    for spec in REGISTRY:
        for ticker in sorted(spec.tickers):
            if spec.attestation == "heartbeat":
                seen = _heartbeat_liveness(spec.indicator, ticker)
                age = _age(seen)
                status = _heartbeat_status(
                    feed_open[ticker], seen, now_pt, heartbeat_fire_pt(spec.chart_tf)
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
                )
            )
    return records
