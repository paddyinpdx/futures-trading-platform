"""Derive TV alert coverage: EXPECTED vs observed.

Reads `alert_observations` — never `levels`/`zones`/`directional_states`.

That distinction is the whole point. **A backfill is indistinguishable from live
traffic in the data tables.** There is no provenance column; `replaced_by_backfill_id`
marks rows a backfill *replaced*, not rows it *inserted*. MES `2DVW` is the proof: its
last live row is 2026-05-29, but a CSV backfill on 2026-07-09 (`backfill_history` id 91)
laid down a contiguous block of rows dated through 07-09. `MAX(created_at) FROM levels`
would have read that source as fresh while it had been silent for 41 days — and
backfilling a dead source is the natural first thing an operator does after noticing it,
so the spoof fires exactly when the check matters most.

`alert_observations` is written only from the alert hot path, at *arrival* time. It
cannot be backfilled.

**Advisory only.** Nothing here pages. `apps/health/main.py` keys on the top-level
`status` of `/check-indicators-health`, which this module does not touch. A newly-wired
chart and a .pine typo look identical to a checker; neither should wake anyone.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from constants.coverage import (
    COVERAGE_TICKERS,
    EXPECTED_SOURCE_MAX_AGE_MIN,
    REOPEN_GRACE_MIN,
)
from repositories import Repositories
from utils.instruments import is_market_open

CoverageStatus = Literal["ok", "stale", "never_seen", "feed_closed"]


def _feed_expected(ticker: str, now: datetime) -> bool:
    """True only when the feed has been expected continuously for the grace window.

    Checking `is_market_open(now)` alone is not enough. Age is wall-clock, so at 15:02 PT —
    two minutes after the CME maintenance halt lifts — the newest observation is 61 minutes
    old and the market reads OPEN. Every per-bar source would report STALE for the five
    minutes until the first post-reopen bar lands. Same at the Sunday 15:00 PT reopen.

    Requiring the market to have been open `REOPEN_GRACE_MIN` ago suppresses exactly that
    window and nothing else.

    **Known limitation:** `is_market_open(..., allow_extended_hours=True)` does no holiday
    gating (`utils/instruments.py`), so on a full-closure day — Christmas, New Year's, Good
    Friday — every source reads STALE all day. Advisory-only, ~4-6 days a year, and loud in
    the right direction. It does not page.
    """
    return is_market_open(ticker, now, allow_extended_hours=True) and is_market_open(
        ticker, now - timedelta(minutes=REOPEN_GRACE_MIN), allow_extended_hours=True
    )


@dataclass(frozen=True)
class CoverageRecord:
    ticker: str
    source: str
    tf: str | None
    last_seen_at: datetime | None
    age_min: float | None
    max_age_min: int
    feed_expected: bool
    status: CoverageStatus


def _derive_status(feed_expected: bool, age_min: float | None, max_age_min: int) -> CoverageStatus:
    """Silence only means something while the feed is expected to be running.

    Without the market gate (see `_feed_expected`) this reports every source dead each
    weekend and through every CME maintenance halt — which is how monitoring gets
    ignored, and then turned off.
    """
    if not feed_expected:
        return "feed_closed"
    if age_min is None:
        return "never_seen"
    return "stale" if age_min > max_age_min else "ok"


async def check_coverage(repos: Repositories) -> list[CoverageRecord]:
    """One record per (ticker, source) in the expected cross-product. Nothing subsets it.

    Returning the full cross-product is deliberate: a consumer that hand-declares which
    sources it needs will forget one, and a dead source will be silently omitted again —
    the exact bug this exists to prevent, now wearing a dataclass.
    """
    observed = await repos.alert_observations.all_observed()

    # all_observed() is ordered freshest-first, so the first hit per key wins. A source
    # observed on two chart TFs keeps the fresher; TF is reported, never keyed on.
    freshest: dict[tuple[str, str], tuple[str, datetime]] = {}
    for row in observed:
        key = (row["ticker"], row["source"])
        if key not in freshest:
            freshest[key] = (row["tf"], row["last_seen_at"])

    now = datetime.now(timezone.utc)
    records: list[CoverageRecord] = []
    for ticker in sorted(COVERAGE_TICKERS):
        feed_expected = _feed_expected(ticker, now)
        for source, max_age_min in sorted(EXPECTED_SOURCE_MAX_AGE_MIN.items()):
            hit = freshest.get((ticker, source))
            tf, last_seen = hit if hit else (None, None)
            age_min = (now - last_seen).total_seconds() / 60 if last_seen else None
            records.append(
                CoverageRecord(
                    ticker=ticker,
                    source=source,
                    tf=tf,
                    last_seen_at=last_seen,
                    age_min=round(age_min, 1) if age_min is not None else None,
                    max_age_min=max_age_min,
                    feed_expected=feed_expected,
                    status=_derive_status(feed_expected, age_min, max_age_min),
                )
            )
    return records
