"""Alert observations repo — the observed side of TV alert coverage.

One row per (source, ticker, tf, indicator), UPSERTed on every inbound TV alert:
level, trade, or heartbeat. This is the "what actually arrived" half of coverage;
the registry supplies the "what should arrive" half.

Two invariants worth stating at point-of-edit:

**Record the alert's ACTUAL timeframe, never the expected one.** A wrong-TF alert
is the misconfiguration coverage exists to surface — an expected `RVW·5m` going
STALE beside an observed `RVW·15m` reading UNMONITORED. Dropping the row because
the TF mismatched destroys the only evidence of the mistake, and leaves the health
endpoint reporting "never seen".

**`indicator` is part of the key, not a decoration.** Every heartbeat carries
`source='HEARTBEAT'`, so keying on (source, ticker, tf) alone collapses all eight
MNQ heartbeat indicators at tf='5' into one row. The indicator IS the identity of
a heartbeat observation. Non-heartbeat sources store ''.
"""

from datetime import datetime
from typing import TypedDict, cast

from repositories.base import BaseRepository


class AlertObservationRow(TypedDict):
    source: str
    ticker: str
    tf: str
    indicator: str
    last_seen_at: datetime


class AlertObservationsRepository(BaseRepository):
    """UPSERT-on-arrival; read back the full observed set for coverage."""

    async def record(
        self,
        source: str,
        ticker: str,
        seen_at: datetime,
        tf: str | None = None,
        indicator: str | None = None,
    ) -> None:
        """Stamp one (source, ticker, tf, indicator) as seen at `seen_at`.

        `tf=None` (a payload predating chartTfLabel) keys as 'unknown' rather than
        being dropped. The guard on `last_seen_at <` makes a late-delivered webhook
        idempotent — it can never rewind a newer observation.
        """
        await self.execute(
            """
            INSERT INTO alert_observations (source, ticker, tf, indicator, last_seen_at)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (source, ticker, tf, indicator)
            DO UPDATE SET last_seen_at = EXCLUDED.last_seen_at
            WHERE alert_observations.last_seen_at < EXCLUDED.last_seen_at
            """,
            source.upper(),
            ticker,
            tf or "unknown",
            indicator or "",
            seen_at,
        )

    async def all_observed(self) -> list[AlertObservationRow]:
        """Every observation, freshest first. The coverage layer unions this with the
        registry — `EXPECTED ∪ observed` — which is what makes UNMONITORED expressible."""
        return cast(
            list[AlertObservationRow],
            await self.fetch(
                """
                SELECT source, ticker, tf, indicator, last_seen_at
                FROM alert_observations
                ORDER BY last_seen_at DESC
                """,
            ),
        )
