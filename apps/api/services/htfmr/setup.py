"""HTFMR pending setup + filter pipeline.

The setup represents an LRCTAG/HTFPVTSWP alert that has passed alert-time
filters (side, slope-WT, FVG-overlap) and is now waiting for live 1m price
action to satisfy the synthetic-zone reversal trigger.

Filter ordering:
    1. Source + side       — drop disallowed sides per source.
    2. Slope-with-trend    — LRCTAG only; require slope_dir == direction's trend.
    3. FVG-overlap         — skip when a same-direction FVGREV alert fired
                             in the trailing N hours.
    (4. Source-dedup runs at TRIGGER time inside the monitor, not here.)

The synthetic zone math mirrors `scripts/analysis/replay_lrctag_synthetic_zone.py`
exactly. Any change here without a corresponding change there will break
backtest parity.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from typing import Optional
from uuid import UUID

import asyncpg

from repositories.alerts import AlertRepository
from schemas.trading_profiles import HTFMRSettings, HTFMRSourceSettings


class SetupFilterReason(str, Enum):
    """Why a candidate HTFMR setup was rejected at alert time."""

    DISABLED = "htfmr_disabled"
    SOURCE_DISABLED = "source_disabled"
    DISALLOWED_SIDE = "disallowed_side"
    NO_DIRECTION = "missing_direction"
    NO_PRICE = "missing_price"
    SLOPE_AGAINST_TREND = "slope_against_trend"
    SLOPE_FLAT = "slope_flat"
    SLOPE_UNKNOWN = "slope_unknown"
    FVG_OVERLAP = "fvg_overlap"
    UNSUPPORTED_TICKER = "unsupported_ticker"


@dataclass
class SyntheticZone:
    """Bounds of the synthetic reversal box wrapping an alert price."""

    near_edge: float
    far_edge: float
    near_offset: float
    width: float


def compute_synthetic_zone(
    alert_price: float, direction: str, width: float, near_offset: float
) -> SyntheticZone:
    """Wrap a synthetic zone around `alert_price`.

    The alert sits `near_offset` pts inside the near (entry-side) edge; the
    far edge sits `width - near_offset` pts away on the deep side.

    bearish (upper-band / HTF-high tag):
        near_edge = alert - near_offset           (lower bound, entry side)
        far_edge  = alert + (width - near_offset) (upper bound, deep test)

    bullish (lower-band / HTF-low tag):
        near_edge = alert + near_offset           (upper bound, entry side)
        far_edge  = alert - (width - near_offset) (lower bound, deep test)
    """
    is_short = direction == "bearish"
    if is_short:
        near = alert_price - near_offset
        far = alert_price + (width - near_offset)
    else:
        near = alert_price + near_offset
        far = alert_price - (width - near_offset)
    return SyntheticZone(near_edge=near, far_edge=far, near_offset=near_offset, width=width)


@dataclass
class PendingHTFMRSetup:
    """A registered HTFMR setup waiting on the 1m state machine.

    `tagged` records that price has wicked through the far edge (the deep
    test). The trigger fires when a subsequent 1m close pierces back
    through the near edge. `tp1_pts` / `tp2_pts` are the HTFMR-specific TP
    targets (entry-relative points) carried to trade-open time (see
    TradeOpeningSubscriber); they're independent of FVGREV's TP.
    """

    alert_id: UUID
    origin_source: str
    ticker: str
    direction: str
    alert_price: float
    alert_ts: datetime
    side: str
    zone: SyntheticZone
    expires_at: datetime
    tp1_pts: float
    tp2_pts: float
    sl_pad_pts: float
    slope_dir: Optional[str] = None
    tagged: bool = False
    triggered_at: Optional[datetime] = None

    @property
    def is_short(self) -> bool:
        return self.direction == "bearish"


def _check_side(source_cfg: HTFMRSourceSettings, side: str) -> Optional[SetupFilterReason]:
    if side not in source_cfg.sides:
        return SetupFilterReason.DISALLOWED_SIDE
    return None


def _check_slope(
    source_cfg: HTFMRSourceSettings, origin_source: str, slope_dir: Optional[str], side: str
) -> Optional[SetupFilterReason]:
    if origin_source != "LRCTAG":
        return None
    if not source_cfg.require_slope_with_trend:
        return None
    if slope_dir is None:
        return SetupFilterReason.SLOPE_UNKNOWN
    norm = slope_dir.lower()
    if norm == "flat":
        return SetupFilterReason.SLOPE_FLAT
    # Upper tag (short) requires bull slope (overextension into trend).
    # Lower tag (long) requires bear slope.
    expected = "bull" if side == "upper" else "bear"
    if norm != expected:
        return SetupFilterReason.SLOPE_AGAINST_TREND
    return None


async def check_fvg_overlap(
    db_pool: asyncpg.Pool,
    ticker: str,
    direction: str,
    alert_ts: datetime,
    lookback_hr: float,
) -> bool:
    """Return True if a same-direction FVGREV alert fired in the trailing
    `lookback_hr` hours before `alert_ts`."""
    if lookback_hr <= 0:
        return False
    window_start = alert_ts - timedelta(hours=lookback_hr)
    return await AlertRepository(db_pool).has_recent_directional_alert(
        source="FVGREV",
        ticker=ticker,
        bias=direction,
        window_start=window_start,
        window_end=alert_ts,
    )


def build_setup_from_alert(
    *,
    alert_id: UUID,
    origin_source: str,
    ticker: str,
    direction: Optional[str],
    alert_price: Optional[float],
    alert_ts: datetime,
    side: Optional[str],
    slope_dir: Optional[str],
    htfmr_settings: HTFMRSettings,
    source_cfg: HTFMRSourceSettings,
) -> tuple[Optional[PendingHTFMRSetup], Optional[SetupFilterReason]]:
    """Apply alert-time filters and (on pass) construct a PendingHTFMRSetup.

    FVG-overlap is a DB-bound check — call `check_fvg_overlap` separately
    and return early before invoking this builder.

    Returns (setup, None) on pass or (None, reason) on filter rejection.
    """
    if direction not in ("bullish", "bearish"):
        return None, SetupFilterReason.NO_DIRECTION
    if alert_price is None or alert_price <= 0:
        return None, SetupFilterReason.NO_PRICE
    if not side:
        return None, SetupFilterReason.DISALLOWED_SIDE

    if reason := _check_side(source_cfg, side):
        return None, reason
    if reason := _check_slope(source_cfg, origin_source, slope_dir, side):
        return None, reason

    zone = compute_synthetic_zone(
        alert_price=alert_price,
        direction=direction,
        width=htfmr_settings.zone.width_pts,
        near_offset=htfmr_settings.zone.near_offset_pts,
    )

    return (
        PendingHTFMRSetup(
            alert_id=alert_id,
            origin_source=origin_source,
            ticker=ticker,
            direction=direction,
            alert_price=alert_price,
            alert_ts=alert_ts,
            side=side,
            zone=zone,
            expires_at=alert_ts + timedelta(hours=htfmr_settings.window_hr),
            tp1_pts=source_cfg.tp1_pts,
            tp2_pts=source_cfg.tp2_pts,
            sl_pad_pts=source_cfg.sl_pad_pts,
            slope_dir=slope_dir,
        ),
        None,
    )
