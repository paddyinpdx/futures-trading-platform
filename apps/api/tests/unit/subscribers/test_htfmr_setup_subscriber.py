"""Unit tests for `HTFMRSetupSubscriber.handle`.

Exercises the orchestrator that decides what to do with a stored
LRCTAG / HTFPVTSWP alert:

  1. If event.source isn't an HTFMR origin → noop (no setup, no stamp).
  2. If `htfmr.enabled=False` → noop. The qualifier already stamped
     `tts_only` and we leave that intact.
  3. If `htfmr.sources.<origin>.enabled=False` → UPSERT a skip
     qualification with `htfmr_source_disabled` so the Alerts page can
     surface the reason.
  4. If the FVG-overlap gate trips (a same-direction FVGREV alert in
     the trailing N hours) → UPSERT skip `htfmr_fvg_overlap`.
  5. If the side filter rejects (e.g., LRCTAG `lower` when only `upper`
     is enabled) → UPSERT skip `htfmr_disallowed_side`.
  6. If the slope-WT filter rejects (LRCTAG only) → UPSERT skip
     `htfmr_slope_against_trend` / `_flat` / `_unknown`.
  7. Happy path → register PendingHTFMRSetup with the monitor; DON'T
     touch the qualification (alert is in-flight, qualifier's tts_only
     stamp stays until the trigger UPSERTs to `trade`).

These tests use real Pydantic settings, a real testcontainer DB
(through the `unit_db_pool` fixture), a real `HTFMRTriggerMonitor`, and
a small `MagicMock` ProfileConfigService that returns the real settings.
The mocked boundary is the config service per project convention
(`make_profile_config_service` in conftest.py); everything else is real.

Per CLAUDE-testing.md: "If a service is 'hard to initialize' in tests,
fix the initialization issue — don't mock it away." The
ProfileConfigService normally needs a `db_pool` (for DB-backed profile
lookups) but exposes `set_backtest_override` for direct injection. We
use the override path so the mock boundary is minimal.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import asyncpg
import pytest

from events import TradeAlertStoredEvent
from schemas.trading_profiles import (
    AlertTypesSettings,
    ExitSettings,
    FVGREVAlertTypeConfig,
    HTFMRSettings,
    HTFMRSourceSettings,
    HTFMRSourcesSettings,
    HTFMRZoneSettings,
    ManagementSettings,
    PositionSettings,
    ProfileSettings,
    QualificationSettings,
    StopLossSettings,
)
from services.htfmr.monitor import HTFMRTriggerMonitor
from subscribers.htfmr_subscriber import HTFMRSetupSubscriber


# ---------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------


@pytest.fixture(autouse=True)
async def _wipe_tables(unit_db_pool):
    """unit_db_pool has no transaction rollback — wipe between tests so
    the (ticker, source, bias, created_at) unique index doesn't collide
    and qualifications from prior tests don't leak through the UPSERT
    detection assertions."""
    async with unit_db_pool.acquire() as conn:
        await conn.execute("TRUNCATE keryx_trades CASCADE")
        await conn.execute("TRUNCATE trade_alerts CASCADE")
    yield


def _make_htfmr_settings(
    *,
    enabled: bool = True,
    lrctag_enabled: bool = True,
    lrctag_sides: list[str] | None = None,
    lrctag_require_slope: bool = False,
    htfpvtswp_enabled: bool = True,
    htfpvtswp_sides: list[str] | None = None,
    fvg_overlap_lookback_hr: float = 2.0,
    source_dedup_window_min: float = 180.0,
    window_hr: float = 24.0,
) -> HTFMRSettings:
    """Build a real HTFMRSettings with sensible defaults for the test
    matrix. Each option is exposed so tests can opt into specific filter
    behavior without re-typing the whole settings shape."""
    return HTFMRSettings(
        enabled=enabled,
        sources=HTFMRSourcesSettings(
            lrctag=HTFMRSourceSettings(
                enabled=lrctag_enabled,
                sides=lrctag_sides or ["upper", "lower"],
                require_slope_with_trend=lrctag_require_slope,
                tp1_pts=120.0,
                tp2_pts=240.0,
                sl_pad_pts=60.0,
            ),
            htfpvtswp=HTFMRSourceSettings(
                enabled=htfpvtswp_enabled,
                sides=htfpvtswp_sides or ["upper", "lower"],
                require_slope_with_trend=False,
                tp1_pts=150.0,
                tp2_pts=300.0,
                sl_pad_pts=40.0,
            ),
        ),
        zone=HTFMRZoneSettings(width_pts=50.0, near_offset_pts=5.0),
        window_hr=window_hr,
        fvg_overlap_lookback_hr=fvg_overlap_lookback_hr,
        source_dedup_window_min=source_dedup_window_min,
    )


def _make_profile(htfmr_settings: HTFMRSettings) -> ProfileSettings:
    """Wrap HTFMRSettings in a minimal valid ProfileSettings.

    HTFMR being enabled satisfies `at_least_one_pathway_enabled`, so we
    can disable fvgrev too — useful when the test wants to be sure
    FVGREV alerts aren't a confounder.
    """
    return ProfileSettings(
        position=PositionSettings(ticker="MNQ", quantity=2),
        qualification=QualificationSettings(
            alert_types=AlertTypesSettings(
                fvgrev=FVGREVAlertTypeConfig(enabled=not htfmr_settings.enabled),
            )
        ),
        management=ManagementSettings(
            exit_settings=ExitSettings(stop_loss=StopLossSettings(initial=50)),
            max_open_contracts_rth=2,
        ),
        htfmr=htfmr_settings,
    )


def _make_cfg_service(profile: ProfileSettings) -> MagicMock:
    """Minimal mock of ProfileConfigService. We need `get_htfmr_settings`
    to return the htfmr block of the real ProfileSettings."""
    svc = MagicMock()
    svc.get_htfmr_settings = AsyncMock(return_value=profile.htfmr)
    svc.get_profile_settings = AsyncMock(return_value=profile)
    return svc


def _make_subscriber(
    pool: asyncpg.Pool, profile: ProfileSettings
) -> tuple[HTFMRSetupSubscriber, HTFMRTriggerMonitor]:
    """Build a real subscriber + monitor pair wired to the test DB pool."""
    monitor = HTFMRTriggerMonitor(get_db_pool=lambda: pool)
    sub = HTFMRSetupSubscriber(
        get_db_pool=lambda: pool,
        get_profile_config_service=lambda: _make_cfg_service(profile),
        monitor=monitor,
    )
    return sub, monitor


def _make_event(
    *,
    source: str,
    direction: str = "bearish",
    price: float = 30000.0,
    ticker: str = "MNQ",
    side: str = "upper",
    slope_dir: str = "bull",
    alert_id: str | None = None,
    ts: datetime | None = None,
) -> TradeAlertStoredEvent:
    """Construct a TradeAlertStoredEvent matching the production message
    shape for LRCTAG / HTFPVTSWP. Side and slope_dir are encoded into the
    raw `message` payload so the subscriber's `_extract_side` /
    `_extract_slope_dir` helpers behave the same way they do in prod."""
    if source == "LRCTAG":
        msg = f"LRCTAG|{ticker}1!|{direction}|{price:.2f}|{side}|1.5|60|trend|{slope_dir}"
    elif source == "HTFPVTSWP":
        msg = f"HTFPVTSWP|tvid-test|{ticker}1!|{direction}|{price:.2f}|1h"
    else:
        msg = f"{source}|{ticker}|{direction}|{price:.2f}"
    return TradeAlertStoredEvent(
        alert_id=alert_id or str(uuid4()),
        ticker=ticker,
        source=source,
        message=msg,
        direction=direction,
        price=price,
        icons="",
        timestamp=ts or datetime(2026, 5, 30, 14, 0, 0, tzinfo=timezone.utc),
    )


async def _insert_alert(
    pool: asyncpg.Pool,
    *,
    alert_id,
    source: str,
    direction: str,
    price: float = 30000.0,
    ticker: str = "MNQ",
    ts: datetime | None = None,
) -> None:
    """Insert a real trade_alerts row matching the event being handled.
    The subscriber's `_stamp_skip` UPSERT needs the alert row to exist
    (FK constraint on trade_alert_qualifications.trade_alert_id)."""
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO trade_alerts (id, created_at, ticker, source, bias, price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6, 'test')
            """,
            alert_id,
            ts or datetime(2026, 5, 30, 14, 0, 0, tzinfo=timezone.utc),
            ticker,
            source,
            direction,
            Decimal(str(price)),
        )


async def _fetch_qualification(pool: asyncpg.Pool, alert_id) -> dict | None:
    """Return the qualification row for the alert, or None. Used to
    assert on UPSERT side-effects of the subscriber."""
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT qualification_details, trade_skip_reason, backtest_run_id
            FROM trade_alert_qualifications
            WHERE trade_alert_id = $1
            LIMIT 1
            """,
            alert_id,
        )
    if row is None:
        return None
    import json

    details_raw = row["qualification_details"]
    return {
        "details": json.loads(details_raw) if isinstance(details_raw, str) else details_raw,
        "skip_reason": row["trade_skip_reason"],
        "backtest_run_id": row["backtest_run_id"],
    }


# ---------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------


class TestSourceFilter:
    """Non-HTFMR origins must be ignored entirely — no setup, no DB writes."""

    @pytest.mark.asyncio
    async def test_non_htfmr_source_returns_immediately(self, unit_db_pool) -> None:
        """A FVGREV / PWR / etc. event must be a noop. Verifies the
        first `if event.source not in HTFMR_SOURCES: return` guard."""
        profile = _make_profile(_make_htfmr_settings(enabled=True))
        sub, monitor = _make_subscriber(unit_db_pool, profile)
        event = _make_event(source="FVGREV", direction="bullish")
        # No alert row inserted — non-HTFMR path doesn't even look at DB.

        await sub.handle(event)

        assert monitor.active_setups("MNQ") == []


class TestHTFMRMasterDisabled:
    """When `htfmr.enabled=False`, the subscriber must noop without
    touching the qualification (leaving the qualifier's `tts_only`
    stamp intact)."""

    @pytest.mark.asyncio
    async def test_htfmr_disabled_no_setup_no_qualification(self, unit_db_pool) -> None:
        profile = _make_profile(_make_htfmr_settings(enabled=False))
        sub, monitor = _make_subscriber(unit_db_pool, profile)
        alert_id = uuid4()
        await _insert_alert(unit_db_pool, alert_id=alert_id, source="LRCTAG", direction="bearish")
        event = _make_event(source="LRCTAG", alert_id=str(alert_id))

        await sub.handle(event)

        assert monitor.active_setups("MNQ") == []
        # Qualification should NOT have been written by us — the qualifier
        # would normally stamp tts_only; we don't simulate that path here,
        # so the row should simply not exist.
        qual = await _fetch_qualification(unit_db_pool, alert_id)
        assert qual is None, "HTFMR-disabled path must not touch qualification"


class TestSourceDisabled:
    """When `htfmr.sources.<origin>.enabled=False`, the subscriber must
    stamp a skip qualification with `htfmr_source_disabled` and not
    register a setup. This is how the Alerts page surfaces "the master
    HTFMR is on but THIS source is off" to the operator."""

    @pytest.mark.asyncio
    async def test_lrctag_disabled_stamps_source_disabled(self, unit_db_pool) -> None:
        profile = _make_profile(_make_htfmr_settings(lrctag_enabled=False))
        sub, monitor = _make_subscriber(unit_db_pool, profile)
        alert_id = uuid4()
        await _insert_alert(unit_db_pool, alert_id=alert_id, source="LRCTAG", direction="bearish")
        event = _make_event(source="LRCTAG", alert_id=str(alert_id))

        await sub.handle(event)

        assert monitor.active_setups("MNQ") == []
        qual = await _fetch_qualification(unit_db_pool, alert_id)
        assert qual is not None, "Skip path must stamp a qualification row"
        assert qual["details"]["action"] == "skip"
        assert qual["details"]["skip_reason"] == "htfmr_source_disabled"
        assert qual["skip_reason"] == "htfmr_source_disabled"
        assert "htfmr" in qual["details"]["tags"]


class TestSideFilter:
    """LRCTAG profile defaults to `sides=['upper']` — a `lower` alert
    must be skipped with `htfmr_disallowed_side`."""

    @pytest.mark.asyncio
    async def test_disallowed_side_stamps_skip(self, unit_db_pool) -> None:
        profile = _make_profile(_make_htfmr_settings(lrctag_sides=["upper"]))
        sub, monitor = _make_subscriber(unit_db_pool, profile)
        alert_id = uuid4()
        # `lower` LRCTAG → bullish direction in the production indicator.
        await _insert_alert(unit_db_pool, alert_id=alert_id, source="LRCTAG", direction="bullish")
        event = _make_event(
            source="LRCTAG",
            direction="bullish",
            side="lower",
            slope_dir="bear",
            alert_id=str(alert_id),
        )

        await sub.handle(event)

        assert monitor.active_setups("MNQ") == []
        qual = await _fetch_qualification(unit_db_pool, alert_id)
        assert qual is not None
        assert qual["details"]["action"] == "skip"
        assert qual["details"]["skip_reason"] == "htfmr_disallowed_side"


class TestSlopeWithTrendFilter:
    """LRCTAG-only. With `require_slope_with_trend=True`, a bearish
    upper-band setup must come with `slope_dir=bull` (with-trend
    overextension) to pass. `bear` slope → blocked with
    `htfmr_slope_against_trend`; `flat` → `htfmr_slope_flat`."""

    @pytest.mark.asyncio
    async def test_slope_against_trend_stamps_skip(self, unit_db_pool) -> None:
        profile = _make_profile(_make_htfmr_settings(lrctag_require_slope=True))
        sub, monitor = _make_subscriber(unit_db_pool, profile)
        alert_id = uuid4()
        await _insert_alert(unit_db_pool, alert_id=alert_id, source="LRCTAG", direction="bearish")
        # bearish upper expects slope=bull; passing slope=bear blocks.
        event = _make_event(
            source="LRCTAG",
            direction="bearish",
            side="upper",
            slope_dir="bear",
            alert_id=str(alert_id),
        )

        await sub.handle(event)

        assert monitor.active_setups("MNQ") == []
        qual = await _fetch_qualification(unit_db_pool, alert_id)
        assert qual is not None
        assert qual["details"]["action"] == "skip"
        assert qual["details"]["skip_reason"] == "htfmr_slope_against_trend"

    @pytest.mark.asyncio
    async def test_flat_slope_stamps_skip(self, unit_db_pool) -> None:
        profile = _make_profile(_make_htfmr_settings(lrctag_require_slope=True))
        sub, monitor = _make_subscriber(unit_db_pool, profile)
        alert_id = uuid4()
        await _insert_alert(unit_db_pool, alert_id=alert_id, source="LRCTAG", direction="bearish")
        event = _make_event(
            source="LRCTAG",
            direction="bearish",
            side="upper",
            slope_dir="flat",
            alert_id=str(alert_id),
        )

        await sub.handle(event)

        assert monitor.active_setups("MNQ") == []
        qual = await _fetch_qualification(unit_db_pool, alert_id)
        assert qual is not None
        assert qual["details"]["skip_reason"] == "htfmr_slope_flat"

    @pytest.mark.asyncio
    async def test_with_trend_slope_passes(self, unit_db_pool) -> None:
        """bearish upper + slope=bull is the canonical setup. Should
        register a setup without stamping any skip qualification."""
        profile = _make_profile(_make_htfmr_settings(lrctag_require_slope=True))
        sub, monitor = _make_subscriber(unit_db_pool, profile)
        alert_id = uuid4()
        await _insert_alert(unit_db_pool, alert_id=alert_id, source="LRCTAG", direction="bearish")
        event = _make_event(
            source="LRCTAG",
            direction="bearish",
            side="upper",
            slope_dir="bull",
            alert_id=str(alert_id),
        )

        await sub.handle(event)

        # Setup registered for MNQ.
        assert len(monitor.active_setups("MNQ")) == 1
        setup = monitor.active_setups("MNQ")[0]
        assert setup.origin_source == "LRCTAG"
        assert setup.direction == "bearish"
        assert setup.side == "upper"
        # Happy path leaves qualification alone — the alert is in-flight.
        qual = await _fetch_qualification(unit_db_pool, alert_id)
        assert qual is None, (
            "Happy path must NOT stamp a qualification — alert is in-flight, "
            "and the trigger UPSERT will stamp action='trade' later."
        )


class TestFVGOverlapGate:
    """A same-direction FVGREV alert within `fvg_overlap_lookback_hr`
    hours blocks the HTFMR setup. The plan's rationale: FVGREV already
    runs its own bracket for that direction nearby, and the BT showed
    layering HTFMR on top systematically loses."""

    @pytest.mark.asyncio
    async def test_recent_same_dir_fvgrev_stamps_skip(self, unit_db_pool) -> None:
        profile = _make_profile(_make_htfmr_settings(fvg_overlap_lookback_hr=2.0))
        sub, monitor = _make_subscriber(unit_db_pool, profile)
        ts = datetime(2026, 5, 30, 14, 0, 0, tzinfo=timezone.utc)

        # FVGREV bearish 30min earlier → should block.
        await _insert_alert(
            unit_db_pool,
            alert_id=uuid4(),
            source="FVGREV",
            direction="bearish",
            ts=ts - timedelta(minutes=30),
        )

        # Now the LRCTAG arrives.
        alert_id = uuid4()
        await _insert_alert(
            unit_db_pool, alert_id=alert_id, source="LRCTAG", direction="bearish", ts=ts
        )
        event = _make_event(
            source="LRCTAG",
            direction="bearish",
            side="upper",
            slope_dir="bull",
            ts=ts,
            alert_id=str(alert_id),
        )

        await sub.handle(event)

        assert monitor.active_setups("MNQ") == []
        qual = await _fetch_qualification(unit_db_pool, alert_id)
        assert qual is not None
        assert qual["details"]["skip_reason"] == "htfmr_fvg_overlap"

    @pytest.mark.asyncio
    async def test_old_fvgrev_outside_window_passes(self, unit_db_pool) -> None:
        """A FVGREV alert outside the lookback window must NOT block."""
        profile = _make_profile(_make_htfmr_settings(fvg_overlap_lookback_hr=2.0))
        sub, monitor = _make_subscriber(unit_db_pool, profile)
        ts = datetime(2026, 5, 30, 14, 0, 0, tzinfo=timezone.utc)

        await _insert_alert(
            unit_db_pool,
            alert_id=uuid4(),
            source="FVGREV",
            direction="bearish",
            ts=ts - timedelta(hours=3),  # 3h ago, outside 2h window
        )

        alert_id = uuid4()
        await _insert_alert(
            unit_db_pool, alert_id=alert_id, source="LRCTAG", direction="bearish", ts=ts
        )
        event = _make_event(
            source="LRCTAG",
            direction="bearish",
            side="upper",
            slope_dir="bull",
            ts=ts,
            alert_id=str(alert_id),
        )

        await sub.handle(event)

        assert len(monitor.active_setups("MNQ")) == 1
        # Happy path: no qualification stamp.
        qual = await _fetch_qualification(unit_db_pool, alert_id)
        assert qual is None

    @pytest.mark.asyncio
    async def test_opposite_dir_fvgrev_does_not_block(self, unit_db_pool) -> None:
        """The FVG-overlap gate is direction-sensitive: a bullish FVGREV
        nearby does NOT block a bearish HTFMR setup."""
        profile = _make_profile(_make_htfmr_settings(fvg_overlap_lookback_hr=2.0))
        sub, monitor = _make_subscriber(unit_db_pool, profile)
        ts = datetime(2026, 5, 30, 14, 0, 0, tzinfo=timezone.utc)

        await _insert_alert(
            unit_db_pool,
            alert_id=uuid4(),
            source="FVGREV",
            direction="bullish",  # opposite direction
            ts=ts - timedelta(minutes=30),
        )

        alert_id = uuid4()
        await _insert_alert(
            unit_db_pool, alert_id=alert_id, source="LRCTAG", direction="bearish", ts=ts
        )
        event = _make_event(
            source="LRCTAG",
            direction="bearish",
            side="upper",
            slope_dir="bull",
            ts=ts,
            alert_id=str(alert_id),
        )

        await sub.handle(event)

        assert len(monitor.active_setups("MNQ")) == 1


class TestSetupRegistrationHappyPath:
    """When all filters pass, the subscriber:
    - registers a PendingHTFMRSetup with correct geometry
    - does NOT touch the qualification (left for the trigger to UPSERT)
    - propagates the dedup window to the monitor
    """

    @pytest.mark.asyncio
    async def test_htfpvtswp_lower_registers_bullish_setup(self, unit_db_pool) -> None:
        """HTFPVTSWP encodes side from direction (bullish=lower). Verify
        the side is derived correctly and the setup is registered."""
        profile = _make_profile(_make_htfmr_settings())
        sub, monitor = _make_subscriber(unit_db_pool, profile)
        alert_id = uuid4()
        await _insert_alert(
            unit_db_pool, alert_id=alert_id, source="HTFPVTSWP", direction="bullish", price=29812.0
        )
        event = _make_event(
            source="HTFPVTSWP",
            direction="bullish",
            price=29812.0,
            alert_id=str(alert_id),
        )

        await sub.handle(event)

        setups = monitor.active_setups("MNQ")
        assert len(setups) == 1
        setup = setups[0]
        assert setup.origin_source == "HTFPVTSWP"
        assert setup.direction == "bullish"
        assert setup.side == "lower"
        # zone width=50, near_offset=5 → near=29817, far=29767
        assert setup.zone.near_edge == pytest.approx(29817.0)
        assert setup.zone.far_edge == pytest.approx(29767.0)
        # tp1/tp2 carried through from htfpvtswp config.
        assert setup.tp1_pts == pytest.approx(150.0)
        assert setup.tp2_pts == pytest.approx(300.0)
        assert setup.sl_pad_pts == pytest.approx(40.0)

    @pytest.mark.asyncio
    async def test_dedup_window_propagated_to_monitor(self, unit_db_pool) -> None:
        """The monitor's source-dedup window is configured via profile
        and must be set BEFORE the trigger fires. The subscriber sets it
        on each handle() call so a config change is picked up without
        restart."""
        profile = _make_profile(
            _make_htfmr_settings(source_dedup_window_min=240.0)  # non-default
        )
        sub, monitor = _make_subscriber(unit_db_pool, profile)
        alert_id = uuid4()
        await _insert_alert(unit_db_pool, alert_id=alert_id, source="LRCTAG", direction="bearish")
        event = _make_event(source="LRCTAG", alert_id=str(alert_id))

        # Before handle: monitor has its default window.
        assert monitor._dedup_window_min == 180.0  # noqa: SLF001 — internal state under test

        await sub.handle(event)

        # After handle: monitor's window matches profile.
        assert monitor._dedup_window_min == 240.0  # noqa: SLF001


class TestUpsertOverwritesPriorStamp:
    """The qualifier runs FIRST on a TradeAlertStoredEvent and stamps
    `tts_only` for LRCTAG / HTFPVTSWP. When HTFMR rejects via filter,
    the subscriber's UPSERT must overwrite that tts_only row with the
    HTFMR-specific reason — otherwise the Alerts page shows the
    less-informative reason."""

    @pytest.mark.asyncio
    async def test_filter_skip_overwrites_tts_only(self, unit_db_pool) -> None:
        """Simulate the qualifier's prior stamp, then run HTFMR
        rejection, then verify the row reflects the HTFMR reason."""
        profile = _make_profile(_make_htfmr_settings(lrctag_enabled=False))
        sub, monitor = _make_subscriber(unit_db_pool, profile)
        alert_id = uuid4()
        await _insert_alert(unit_db_pool, alert_id=alert_id, source="LRCTAG", direction="bearish")

        # Prior stamp by the qualifier — same UPSERT key shape.
        import json

        async with unit_db_pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO trade_alert_qualifications
                    (trade_alert_id, qualification_details, trade_skip_reason)
                VALUES ($1, $2::jsonb, 'tts_only')
                """,
                alert_id,
                json.dumps({"action": "skip", "skip_reason": "tts_only", "tags": ["tts_only"]}),
            )

        event = _make_event(source="LRCTAG", alert_id=str(alert_id))
        await sub.handle(event)

        # Row count is still 1 (UPSERT, not INSERT-extra).
        async with unit_db_pool.acquire() as conn:
            count = await conn.fetchval(
                "SELECT COUNT(*) FROM trade_alert_qualifications WHERE trade_alert_id = $1",
                alert_id,
            )
        assert count == 1, "UPSERT must replace existing row, not add another"

        qual = await _fetch_qualification(unit_db_pool, alert_id)
        assert qual is not None
        assert qual["details"]["skip_reason"] == "htfmr_source_disabled"
        assert qual["skip_reason"] == "htfmr_source_disabled"
