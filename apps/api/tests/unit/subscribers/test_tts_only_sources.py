"""Tests for TTS-only sources (VREV, RCLM).

These sources are stored in trade_alerts so TradeAlertTTSSubscriber announces
them, but they NEVER open trades — no profile toggle exists, and both the
AlertQualifierSubscriber (short-circuit) and TradeOpeningSubscriber
(defense-in-depth) guarantee that.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from events.types import TradeAlertQualifiedEvent, TradeAlertStoredEvent


class TestTtsOnlySourcesConstant:
    """VREV, RCLM, and SPX 0DTE sources are TTS-only — stored but never open trades."""

    def test_tts_only_contents(self):
        from services.data_availability import TTS_ONLY_SOURCES

        assert TTS_ONLY_SOURCES == frozenset({"VREV", "RCLM", "BBREV_CROSS_SPX", "BBREV_DIV_SPX"})

    def test_vrev_not_in_alert_type_mapping(self):
        from services.data_availability import ALERT_TYPE_TO_SOURCES

        known_sources = {s for codes in ALERT_TYPE_TO_SOURCES.values() for s in codes}
        assert "VREV" not in known_sources

    def test_rclm_not_in_alert_type_mapping(self):
        from services.data_availability import ALERT_TYPE_TO_SOURCES

        known_sources = {s for codes in ALERT_TYPE_TO_SOURCES.values() for s in codes}
        assert "RCLM" not in known_sources

    def test_spx_sources_not_in_alert_type_mapping(self):
        """SPX sources are TTS-only, not trade-opening."""
        from services.data_availability import ALERT_TYPE_TO_SOURCES

        known_sources = {s for codes in ALERT_TYPE_TO_SOURCES.values() for s in codes}
        assert "BBREV_CROSS_SPX" not in known_sources
        assert "BBREV_DIV_SPX" not in known_sources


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
    @pytest.mark.parametrize("source", ["VREV", "RCLM", "BBREV_CROSS_SPX", "BBREV_DIV_SPX"])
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
        mock_engine.open_trade_from_qualified_alert.assert_not_called()


class TestQualifierShortCircuit:
    """AlertQualifierSubscriber writes a qualification with trade_skip_reason='tts_only'
    for VREV/RCLM alerts and does NOT publish a qualified or disqualified event.

    This is the PRIMARY guarantee that VREV/RCLM never open trades. Uses a real
    DB (db fixture) for the qualification write so we verify the actual row
    lands in trade_alert_qualifications with the right skip reason.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize("source", ["VREV", "RCLM", "BBREV_CROSS_SPX", "BBREV_DIV_SPX"])
    async def test_tts_only_short_circuits_with_qualification_row(self, source, db):
        from subscribers.alert_subscriber import AlertQualifierSubscriber
        from tests.unit.conftest import make_profile_settings

        # Insert the alert row (FK required for qualification insert)
        alert_id = uuid4()
        await db.execute(
            """INSERT INTO trade_alerts (id, ticker, source, direction, price, tv_alert_message)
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
            #    This is the contract: VREV/RCLM never fire TradeAlertQualifiedEvent
            #    (which would trigger TradeOpeningSubscriber) nor
            #    TradeAlertDisqualifiedEvent (which would TTS "trade alert ignored").
            mock_bus.return_value.publish.assert_not_called()

        # 3. Qualification row exists in DB with trade_skip_reason="tts_only".
        #    This is what the Alerts page reads to show VREV/RCLM as not-traded.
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
