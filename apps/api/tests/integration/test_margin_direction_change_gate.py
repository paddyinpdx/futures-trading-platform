"""Integration (db-backed) RED tests for the overnight margin-gate fix.

The margin gate credits opposing contracts that a direction-change will FREE, so
they don't count against the cap. The credited count must reflect ONLY the
opposing contracts the new alert's source is *allowed* to close (the close-matrix
in _dir_change_filter.closeable_opposing_sources) — NOT every opposite-direction
trade. Two cases that today's direction-only count gets wrong:

  - a MANUAL/non-trade-opening opposing trade is NOT closed (it coexists) → must
    NOT be credited (else the gate over-permits and we hold both over cap);
  - an opposing trade-opening source the opener may NOT close (e.g. FVGREV facing
    an LRCTAG when closes_lrctag=false) is NOT freed → must NOT be credited.

These drive the closeable-aware computation in
AlertQualifierSubscriber._build_gating_context. Uses the real testcontainer DB +
real subscriber (no broker — opposing_contracts is pure pre-broker accounting).
"""

from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from constants.market import PT_TZ
from events.types import TradeAlertStoredEvent
from schemas.trading_profiles import ProfileSettings
from subscribers.alert_subscriber import AlertQualifierSubscriber

PT = PT_TZ

SYSTEM_CONFIG = {"timezone": "America/Los_Angeles"}

PROFILE = {
    "position": {"ticker": "MNQ", "quantity": 2},
    "management": {
        "max_open_contracts_rth": 2,
        "max_open_contracts_overnight": 2,
        "allow_opening_trades_during_extended_hours": True,
    },
    "qualification": {
        "gates": {},
        "alert_types": {
            "fvgrev": {"enabled": True},  # closes_lrctag / closes_htfpvtswp default False
            "lrctag": {"enabled": True},
            "htfpvtswp": {"enabled": True},
        },
    },
}


async def _seed_opposing_short(db_pool, *, alert_source: str, qty: int = 2) -> UUID:
    """Open a SHORT trade (opposing a bullish alert) attributed to `alert_source`,
    so get_open_trades_by_ticker exposes its alert_source via the join."""
    alert_id, qual_id, trade_id = uuid4(), uuid4(), uuid4()
    await db_pool.execute(
        "INSERT INTO trade_alerts (id, ticker, source, bias, tv_alert_message, price) "
        "VALUES ($1, 'MNQ', $2, 'bearish', $3, 30000.0)",
        alert_id,
        alert_source,
        f"{alert_source} bearish",
    )
    await db_pool.execute(
        "INSERT INTO trade_alert_qualifications (id, trade_alert_id) VALUES ($1, $2)",
        qual_id,
        alert_id,
    )
    await db_pool.execute(
        "INSERT INTO keryx_trades (id, ticker, direction, entry_price, trading_account, "
        "status, opened_at, initial_quantity, remaining_quantity, exit_settings, "
        "trade_alert_qualification_id) "
        "VALUES ($1,'MNQ','short',$2,'Backtest','open',$3,$4,$4,$5,$6)",
        trade_id,
        Decimal("30000.0"),
        datetime(2026, 1, 6, 21, 0, tzinfo=PT),
        qty,
        '{"stop_loss": {"price": 30050}}',
        qual_id,
    )
    return trade_id


def _bull_fvgrev_event() -> TradeAlertStoredEvent:
    return TradeAlertStoredEvent(
        alert_id=str(uuid4()),
        ticker="MNQ",
        source="FVGREV",
        message="FVGREV bullish",
        direction="bullish",
        price=30000.0,
        icons="",
        timestamp=datetime(2026, 1, 6, 21, 0, tzinfo=PT),
    )


def _subscriber(db_pool) -> AlertQualifierSubscriber:
    return AlertQualifierSubscriber(
        get_db_pool=lambda: db_pool,
        get_profile_config_service=lambda: None,
        get_price_provider=lambda: None,
    )


@pytest.mark.asyncio
async def test_manual_opposing_not_credited(db):
    """A MANUAL opposing trade is NOT closed by an FVGREV reversal (coexists), so
    it must NOT be credited as freed. RED: today's direction-only count credits it."""
    await _seed_opposing_short(db, alert_source="MANUAL", qty=2)
    ctx = await _subscriber(db)._build_gating_context(
        _bull_fvgrev_event(), ProfileSettings.model_validate(PROFILE), SYSTEM_CONFIG, db, "MNQ"
    )
    assert ctx.open_contracts == 2
    assert ctx.opposing_contracts == 0  # manual short is NOT closeable by FVGREV


@pytest.mark.asyncio
async def test_uncloseable_source_opposing_not_credited(db):
    """FVGREV may not close LRCTAG (closes_lrctag default False), so an opposing
    LRCTAG must NOT be credited. RED: today's count credits it."""
    await _seed_opposing_short(db, alert_source="LRCTAG", qty=2)
    ctx = await _subscriber(db)._build_gating_context(
        _bull_fvgrev_event(), ProfileSettings.model_validate(PROFILE), SYSTEM_CONFIG, db, "MNQ"
    )
    assert ctx.open_contracts == 2
    assert ctx.opposing_contracts == 0  # FVGREV cannot close LRCTAG → not freed


@pytest.mark.asyncio
async def test_own_source_opposing_is_credited(db):
    """CONTROL: an opposing FVGREV IS closeable by an FVGREV reversal (a source
    always closes its own) → credited. Green before and after the fix."""
    await _seed_opposing_short(db, alert_source="FVGREV", qty=2)
    ctx = await _subscriber(db)._build_gating_context(
        _bull_fvgrev_event(), ProfileSettings.model_validate(PROFILE), SYSTEM_CONFIG, db, "MNQ"
    )
    assert ctx.open_contracts == 2
    assert ctx.opposing_contracts == 2  # FVGREV closes its own opposing


@pytest.mark.asyncio
async def test_manual_opener_credits_all_opposing(db):
    """A manual/unknown opener closes ALL opposing (closeable_opposing_sources →
    None), so every opposite-direction contract is credited as freed."""
    await _seed_opposing_short(db, alert_source="FVGREV", qty=1)
    await _seed_opposing_short(db, alert_source="LRCTAG", qty=1)
    event = _bull_fvgrev_event()
    event.source = "MANUAL"  # not a trade-opening source → closeable None → close all
    ctx = await _subscriber(db)._build_gating_context(
        event, ProfileSettings.model_validate(PROFILE), SYSTEM_CONFIG, db, "MNQ"
    )
    assert ctx.open_contracts == 2
    assert ctx.opposing_contracts == 2  # manual closes all opposing


@pytest.mark.asyncio
async def test_mixed_sources_only_closeable_credited(db):
    """Mixed opposing book: 1 FVGREV (closeable by FVGREV) + 1 LRCTAG (not). A new
    FVGREV credits only the FVGREV contract; the LRCTAG is left (and would yield)."""
    await _seed_opposing_short(db, alert_source="FVGREV", qty=1)
    await _seed_opposing_short(db, alert_source="LRCTAG", qty=1)
    ctx = await _subscriber(db)._build_gating_context(
        _bull_fvgrev_event(), ProfileSettings.model_validate(PROFILE), SYSTEM_CONFIG, db, "MNQ"
    )
    assert ctx.open_contracts == 2
    assert ctx.opposing_contracts == 1  # only the FVGREV short is closeable
