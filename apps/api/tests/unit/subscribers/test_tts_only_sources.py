"""Behavioral tests for TTS-only sources (PIN, VREV, E, SPX 0DTE).

These sources are stored in trade_alerts so TradeAlertTTSSubscriber announces
them, but they NEVER open trades — no profile toggle exists, and both the
AlertQualifierSubscriber (short-circuit) and TradeOpeningSubscriber
(defense-in-depth) guarantee that.

Constant/mapping invariants for TTS_ONLY_SOURCES live in
tests/unit/services/test_power_family_constants.py.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal
from typing import cast
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from domain.types import TradeAlertMetadataDict
from events.types import TradeAlertQualifiedEvent, TradeAlertStoredEvent


class TestTradeOpeningGuard:
    """TradeOpeningSubscriber refuses to open trades for TTS-only sources even
    if a qualified event somehow reaches it (defense-in-depth).

    Mocks are justified here: the TTS_ONLY_SOURCES guard fires as the first
    check in handle(), BEFORE trading_engine / profile_config_service / db_pool
    are accessed. The key assertion is assert_not_called() on the engine —
    which proves the guard short-circuits before reaching the trade-opening
    path. A real-dep version would require full TradeService + DB setup just
    to test a 3-line early-return.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize("source", ["PIN", "VREV", "E", "BBREV_CROSS_SPX", "BBREV_DIV_SPX"])
    async def test_no_trade_opened(self, source):
        from subscribers.alert_subscriber import TradeOpeningSubscriber

        mock_engine = AsyncMock()
        subscriber = TradeOpeningSubscriber(
            get_trading_engine=MagicMock(return_value=mock_engine),
            get_profile_config_service=MagicMock(return_value=None),
            get_db_pool=MagicMock(return_value=AsyncMock()),
        )

        event = TradeAlertQualifiedEvent(
            alert_id=str(uuid4()),
            ticker="MNQ",
            source=source,
            message=f"{source}|123456|MNQ1!|bullish|2.0|2.5|0.10|y|100.00|110.00|99.00|107.50|0",
            direction="bullish",
            price=107.5,
            icons="",
            timestamp=datetime.now(timezone.utc),
            trade_alert_qualification_id=str(uuid4()),
            qualification_details={"action": "trade", "tags": []},
            qualification_tags=[],
            trade_opened=False,
            trade_id=None,
        )
        result = await subscriber.handle(event)

        assert result["action"] == "skip"
        assert result["reason"] == "tts_only"
        assert result["trade"] is None
        mock_engine.create_market_order_for_trade_alert.assert_not_called()


class TestQualifierShortCircuit:
    """AlertQualifierSubscriber writes a qualification with trade_skip_reason='tts_only'
    for VREV/PIN/E alerts and does NOT publish a qualified or disqualified event.

    This is the PRIMARY guarantee that VREV/PIN/E never open trades. Uses a real
    DB (db fixture) for the qualification write so we verify the actual row
    lands in trade_alert_qualifications with the right skip reason.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize("source", ["PIN", "VREV", "E", "BBREV_CROSS_SPX", "BBREV_DIV_SPX"])
    async def test_tts_only_short_circuits_with_qualification_row(self, source, db):
        from subscribers.alert_subscriber import AlertQualifierSubscriber
        from tests.unit.conftest import make_profile_settings

        # Insert the alert row (FK required for qualification insert)
        alert_id = uuid4()
        await db.execute(
            """INSERT INTO trade_alerts (id, ticker, source, bias, price, tv_alert_message)
               VALUES ($1, $2, $3, $4, $5, $6)""",
            alert_id,
            "MNQ",
            source,
            "bullish",
            Decimal("25515.00"),
            f"{source}|444|MNQ1!|bullish|...",
        )

        profile_settings = make_profile_settings(ticker="MNQ")
        mock_pcs = MagicMock()
        mock_pcs.get_profile_settings = AsyncMock(return_value=profile_settings)

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: mock_pcs,
        )

        event = TradeAlertStoredEvent(
            alert_id=str(alert_id),
            ticker="MNQ",
            source=source,
            message=f"{source}|444|MNQ1!|bullish|2.0|2.5|0.10|n|100|110|99|107|0",
            direction="bullish",
            price=25515.0,
            icons="",
            timestamp=datetime.now(timezone.utc),
        )

        with patch("subscribers.alert_subscriber.get_event_bus") as mock_bus:
            mock_bus.return_value.publish = AsyncMock()
            result = await subscriber.handle(event)

            # 1. Return value: short-circuit with action=skip / reason=tts_only
            assert result["action"] == "skip"
            assert result["reason"] == "tts_only"

            # 2. NO downstream event published (neither qualified nor disqualified).
            #    This is the contract: VREV/PIN/E never fire TradeAlertQualifiedEvent
            #    (which would trigger TradeOpeningSubscriber) nor
            #    TradeAlertDisqualifiedEvent (which would TTS "trade alert ignored").
            mock_bus.return_value.publish.assert_not_called()

        # 3. Qualification row exists in DB with trade_skip_reason="tts_only".
        #    This is what the Alerts page reads to show VREV/PIN/E as not-traded.
        row = await db.fetchrow(
            "SELECT trade_skip_reason, qualification_details "
            "FROM trade_alert_qualifications WHERE trade_alert_id = $1",
            alert_id,
        )
        assert row is not None, f"No qualification row written for {source}"
        assert row["trade_skip_reason"] == "tts_only"
        # Early-disqualification writes minimal details; action is not 'trade'
        details = row["qualification_details"]
        if isinstance(details, str):
            details = json.loads(details)
        assert details.get("action") != "trade"


class TestConfirmedReversalRouting:
    """LRCTAG/HTFPVTSWP are dual-natured: the RAW tag/sweep is TTS-only, but the
    CONFIRMED reversal (carrying `metadata.htf_mean_reversion`) flows through the
    NORMAL qualifier — so it inherits the shared gates, including
    `last_entry_time_during_rth`.

    Regression guard for the prod bug (trade 23a311ce) where the old HTFMR
    mechanism bypassed the qualifier and opened a LRCTAG/HTFPVTSWP trade PAST
    the last-entry cutoff. The cutover routes confirmed reversals through the
    qualifier, so the cutoff now applies.
    """

    @staticmethod
    def _make_time_context(current_time):
        tc = MagicMock()
        tc.current_time = current_time
        tc.get_levels = MagicMock(return_value={})
        tc.get_active_zones = MagicMock(return_value=[])
        tc.get_market_conditions = MagicMock(return_value=None)
        tc.prices = []
        tc.bb_pctb = None
        tc.get_price = MagicMock(return_value=None)
        return tc

    @staticmethod
    def _confirmed_event(alert_id, current_time, *, confirmed: bool):
        meta = (
            {
                "htf_mean_reversion": {
                    "origin_source": "LRCTAG",
                    "confirmed_reversal": True,
                    "near_edge": 30090.0,
                    "far_edge": 30160.0,
                    "side": "upper",
                }
            }
            if confirmed
            else None
        )
        return TradeAlertStoredEvent(
            alert_id=str(alert_id),
            ticker="MNQ",
            source="LRCTAG",
            message="LRCTAG|MNQ1!|bearish|30100.0|rev|30150.0|30090.0|30160.0|x|bull|upper|1H|1|x",
            direction="bearish",
            price=30100.0,
            icons="",
            timestamp=current_time,
            metadata=cast("TradeAlertMetadataDict | None", meta),
            time_context=TestConfirmedReversalRouting._make_time_context(current_time),
        )

    async def _insert_lrctag_alert(self, db):
        from decimal import Decimal as _D

        alert_id = uuid4()
        await db.execute(
            """INSERT INTO trade_alerts (id, ticker, source, bias, price, tv_alert_message)
               VALUES ($1, $2, $3, $4, $5, $6)""",
            alert_id,
            "MNQ",
            "LRCTAG",
            "bearish",
            _D("30100.00"),
            "LRCTAG|...|rev|...",
        )
        return alert_id

    def _profile_svc(self):
        from tests.unit.conftest import make_profile_config_service, make_profile_settings

        settings = make_profile_settings(ticker="MNQ", last_entry_time_during_rth="12:00")
        return make_profile_config_service(settings)

    @pytest.mark.asyncio
    @patch("subscribers.alert_subscriber._build_usable_alert_pairs")
    @patch("subscribers.alert_subscriber.get_event_bus")
    async def test_confirmed_reversal_past_cutoff_is_skipped(self, mock_bus, mock_pairs, db):
        """A confirmed LRCTAG reversal AFTER last_entry_time_during_rth (during
        RTH) is disqualified — proving (a) it is NOT tts_only short-circuited
        (it reached the gate), and (b) the cutoff applies to LRCTAG."""
        from constants.market import PT_TZ
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        mock_pairs.return_value = {("LRCTAG", "MNQ")}
        mock_bus.return_value.publish = AsyncMock()

        alert_id = await self._insert_lrctag_alert(db)
        # 12:30 PT on a weekday (RTH), AFTER the 12:00 cutoff.
        post_cutoff = PT_TZ.localize(datetime(2026, 1, 15, 12, 30))
        event = self._confirmed_event(alert_id, post_cutoff, confirmed=True)

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: self._profile_svc(),
            get_price_provider=lambda: None,
        )
        result = await subscriber.handle(event)

        assert result["action"] == "disqualified"
        assert result["reason"] == "past_last_entry_time_during_rth"

    @pytest.mark.asyncio
    @patch("subscribers.alert_subscriber._build_usable_alert_pairs")
    @patch("subscribers.alert_subscriber.get_event_bus")
    async def test_raw_lrctag_tag_is_tts_only(self, mock_bus, mock_pairs, db):
        """The RAW LRCTAG tag (no htf_mean_reversion metadata) stays TTS-only —
        the metadata discriminator distinguishes raw from confirmed."""
        from constants.market import PT_TZ
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        mock_pairs.return_value = {("LRCTAG", "MNQ")}
        mock_bus.return_value.publish = AsyncMock()

        alert_id = await self._insert_lrctag_alert(db)
        post_cutoff = PT_TZ.localize(datetime(2026, 1, 15, 12, 30))
        event = self._confirmed_event(alert_id, post_cutoff, confirmed=False)

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: self._profile_svc(),
            get_price_provider=lambda: None,
        )
        result = await subscriber.handle(event)

        assert result["action"] == "skip"
        assert result["reason"] == "tts_only"


class TestConfirmedReversalMetadataIsStringInBacktest:
    """Backtest replay surfaces trade_alerts.metadata (JSONB) as a JSON *string*
    (asyncpg does not auto-decode JSONB), whereas the live path passes a dict.

    Regression guard: confirmed HTF reversals must be detected as confirmed in
    BOTH forms. Before the fix, `_is_confirmed_reversal` required
    isinstance(md, dict), so every confirmed reversal in a backtest was
    misclassified as a raw tag -> tts_only -> the HTF sources never opened a
    single trade in any backtest (the 2026-06-01 sweep). The existing routing
    tests only exercised dict metadata, so they passed while backtests were
    silently broken.
    """

    @staticmethod
    def _event(metadata):
        return TradeAlertStoredEvent(
            alert_id=str(uuid4()),
            ticker="MNQ",
            source="LRCTAG",
            message="LRCTAG|MNQ1!|bearish|30100.0|rev|...",
            direction="bearish",
            price=30100.0,
            icons="",
            timestamp=datetime(2026, 1, 15, tzinfo=timezone.utc),
            metadata=metadata,
        )

    def test_confirmed_reversal_detected_when_metadata_is_dict(self):
        from subscribers.alert_subscriber import _is_confirmed_reversal

        md = {"htf_mean_reversion": {"origin_source": "LRCTAG", "side": "upper"}}
        assert _is_confirmed_reversal(self._event(md)) is True

    def test_confirmed_reversal_detected_when_metadata_is_json_string(self):
        from subscribers.alert_subscriber import _is_confirmed_reversal

        md = {"htf_mean_reversion": {"origin_source": "LRCTAG", "side": "upper"}}
        assert _is_confirmed_reversal(self._event(json.dumps(md))) is True

    def test_raw_tag_not_confirmed_for_dict_or_string(self):
        from subscribers.alert_subscriber import _is_confirmed_reversal

        # A raw tag carries other metadata but no htf_mean_reversion key.
        raw = {"some_other_key": 1}
        assert _is_confirmed_reversal(self._event(raw)) is False
        assert _is_confirmed_reversal(self._event(json.dumps(raw))) is False
        assert _is_confirmed_reversal(self._event(None)) is False

    def test_malformed_string_metadata_is_safe(self):
        from subscribers.alert_subscriber import _is_confirmed_reversal

        assert _is_confirmed_reversal(self._event("not-json{")) is False
