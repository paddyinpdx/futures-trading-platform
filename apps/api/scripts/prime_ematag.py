#!/usr/bin/env python3
"""Prime EMATAG trade alerts into the DB by driving the REAL detector offline.

WHY THIS EXISTS: the backtester replays stored alerts, and the EMATAG detector
emits unreliably from the downsampled replay stream (it under-emits and inflates the
EMA slope). Changing a detector parameter therefore means regenerating the alert set
offline by driving the real `EMATagDetectorSubscriber` over the continuous
(back-adjusted) price frame, then replaying it.

WHAT IT DOES (honors the FULL live detector config):
  1. Marks the ticker's currently-active EMATAG alerts replaced (clean slate).
  2. Computes the prime fingerprint (detector config + rollover offset-map version
     + detector code version) and stores it on the batch — this is what the
     backtest staleness guard compares against.
  3. Feeds the continuous price stream for the window through the real detector
     (one persistent instance → warms up once, accumulates forward, no lookahead).
  4. Tags every freshly-emitted EMATAG alert with created_by_backfill_id = the new
     backfill_history batch, so the backtest replays exactly this set.
  5. Resolves any open ematag_prime_requests breadcrumb the guard wrote that this
     window now covers.

Then run the backtest over the same window; the staleness guard passes because the
primed fingerprint matches the profile.

Usage, from apps/api with DATABASE_URL set:
  python scripts/prime_ematag.py --ticker MNQ --start 2026-06-15 --end 2026-06-19
  # --steep N is an optional sweep override; omit it so the fingerprint matches.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import date, datetime
from pathlib import Path

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config.loader import load_system_config  # noqa: E402
from events import init_event_bus  # noqa: E402
from events.types import PriceUpdatedEvent  # noqa: E402
from repositories.contract_rollovers import ContractRolloverRepository  # noqa: E402
from repositories.ematag_prime_requests import EmatagPrimeRequestRepository  # noqa: E402
from schemas.trading_profiles import ProfileSettings  # noqa: E402
from services.ematag_prime import compute_ematag_payload  # noqa: E402
from services.price_fetch_service import PriceFetchService  # noqa: E402
from services.profile_config import ProfileConfigService, set_profile_config_service  # noqa: E402
from subscribers.ematag_detector_subscriber import EMATagDetectorSubscriber  # noqa: E402
from utils.instruments import get_trading_days  # noqa: E402

TZ = "US/Pacific"


class _StubConfigService:
    """Returns a fixed ProfileSettings (with the swept steep_slope_pts) to the detector."""

    def __init__(self, settings: ProfileSettings) -> None:
        self._settings = settings

    async def get_profile_settings(self) -> ProfileSettings:
        return self._settings


def _parse_date(s: str) -> date:
    return datetime.strptime(s, "%Y-%m-%d").date()


async def _main(ticker: str, steep: float | None, start: date, end: date) -> None:
    pool = await asyncpg.create_pool(os.environ["DATABASE_URL"], min_size=1, max_size=3)
    assert pool is not None
    try:
        system_config = await load_system_config(pool)
        pcs = ProfileConfigService(pool, system_config.model_dump())
        await pcs.load_active_profile()
        set_profile_config_service(pcs)
        init_event_bus()  # store_trade_alert publishes to it; no subscribers registered → no trades

        # Honor the FULL live detector config (so the primed batch's fingerprint
        # matches what the backtest guard recomputes). --steep is an optional sweep
        # override; omit it for a prime that aligns with the profile.
        settings = await pcs.get_profile_settings()
        if steep is not None:
            settings.qualification.alert_types.ematag.steep_slope_pts = steep

        fingerprint, payload = await compute_ematag_payload(
            settings, ticker, ContractRolloverRepository(pool)
        )

        price_fetch = PriceFetchService(lambda: pool)
        detector = EMATagDetectorSubscriber(
            get_db_pool=lambda: pool,
            get_profile_config_service=lambda: _StubConfigService(settings),
        )

        async with pool.acquire() as conn:
            batch_id = await conn.fetchval(
                """INSERT INTO backfill_history
                   (ticker, source, data_range_start, data_range_end, row_count, filename,
                    config_fingerprint, config_detail)
                   VALUES ($1,'EMATAG',$2,$3,0,$4,$5,$6) RETURNING id""",
                ticker,
                start,
                end,
                f"ematag_{fingerprint}_prime",
                fingerprint,
                json.dumps(payload),
            )
            replaced = await conn.execute(
                "UPDATE trade_alerts SET replaced_by_backfill_id=$1 "
                "WHERE source='EMATAG' AND ticker=$2 AND replaced_by_backfill_id IS NULL",
                batch_id,
                ticker,
            )
        print(
            f"batch {batch_id} (fp {fingerprint}): marked prior active EMATAG replaced ({replaced})"
        )

        days = [d for d in get_trading_days(start, end, ticker) if d.weekday() != 6]
        for i, d in enumerate(days):
            ticks = await price_fetch.get_continuous_prices(ticker, d, TZ)
            for ts, price in ticks:
                await detector.handle(
                    PriceUpdatedEvent(ticker=ticker, price=price, timestamp=ts, source="prime")
                )
            if (i + 1) % 20 == 0:
                print(f"  fed {i + 1}/{len(days)} days ({d})")

        async with pool.acquire() as conn:
            tagged = await conn.fetchval(
                "WITH upd AS (UPDATE trade_alerts SET created_by_backfill_id=$1 "
                "WHERE source='EMATAG' AND ticker=$2 AND replaced_by_backfill_id IS NULL "
                "AND created_by_backfill_id IS NULL RETURNING 1) SELECT count(*) FROM upd",
                batch_id,
                ticker,
            )
            await conn.execute(
                "UPDATE backfill_history SET row_count=$1 WHERE id=$2", tagged, batch_id
            )

        # Resolve any open breadcrumb the guard wrote that this window now covers.
        resolved = await EmatagPrimeRequestRepository(pool).resolve_covered(ticker, start, end)
        print(
            f"PRIMED {ticker} fp={fingerprint}: {tagged} EMATAG alerts → batch {batch_id} "
            f"({resolved} prime-request(s) resolved)"
        )
    finally:
        await pool.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--ticker", default="MNQ")
    p.add_argument(
        "--steep",
        type=float,
        default=None,
        help="Optional steep_slope_pts sweep override. Omit to use the live profile "
        "(so the primed fingerprint matches the backtest guard).",
    )
    p.add_argument("--start", required=True)
    p.add_argument("--end", required=True)
    args = p.parse_args()
    asyncio.run(_main(args.ticker, args.steep, _parse_date(args.start), _parse_date(args.end)))
