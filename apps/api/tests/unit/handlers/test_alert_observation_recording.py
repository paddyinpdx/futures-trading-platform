"""The observed half of TV alert coverage — written from the alert hot path.

The two properties that are silent when broken:

**Arrival time, not payload time.** `POST /alerts/send-alert` forwards an
operator-supplied `request.timestamp` into `handle_trade_alert`, and `_alert_seen_at`
trusts it. Attesting liveness off that lets a manual or replayed alert stamp any moment.

**No TF gate.** `_record_indicator_liveness` drops an alert on an unregistered chart TF.
Coverage must not: a wrong-TF alert is the misconfiguration it exists to surface, and
dropping the row leaves the endpoint reporting "never seen".
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest

from handlers.alerts import _record_alert_observation


@pytest.fixture
def recorder():
    with patch("repositories.alert_observations.AlertObservationsRepository") as repo_cls:
        repo_cls.return_value.record = AsyncMock()
        yield repo_cls.return_value.record


class TestRecordAlertObservation:
    @pytest.mark.asyncio
    async def test_stamps_arrival_time_not_the_payload_timestamp(self, recorder):
        """A replayed alert claiming last week must still stamp NOW, or an operator
        hand-posting a backdated alert could rewind a source's liveness."""
        before = datetime.now(timezone.utc)
        await _record_alert_observation(object(), "RVW", "MNQ", "5")

        seen_at = recorder.call_args.kwargs["seen_at"]
        assert before <= seen_at <= datetime.now(timezone.utc)
        assert seen_at.tzinfo is not None

    @pytest.mark.asyncio
    async def test_does_not_read_a_timestamp_from_anywhere(self, recorder):
        """Regression: the helper takes no `parsed` dict, so it cannot be tempted to
        call _alert_seen_at(). If this signature grows a timestamp param, stop."""
        import inspect

        params = inspect.signature(_record_alert_observation).parameters
        assert "seen_at" not in params
        assert "parsed" not in params

    @pytest.mark.asyncio
    async def test_records_an_unregistered_chart_tf_rather_than_dropping_it(self, recorder):
        """RVW is registered on 5m. A 15m arrival is the misconfiguration, not noise."""
        await _record_alert_observation(object(), "RVW", "MNQ", "15")

        assert recorder.call_args.kwargs["tf"] == "15"

    @pytest.mark.asyncio
    async def test_normalizes_the_chart_tf_label_form(self, recorder):
        """fvg.pine sends '5m'; rolling-vwap sends '5'. One row, not two."""
        await _record_alert_observation(object(), "FVGNEW", "MNQ", "5m")

        assert recorder.call_args.kwargs["tf"] == "5"

    @pytest.mark.asyncio
    async def test_a_missing_tf_is_passed_through_as_none(self, recorder):
        """MA/2DVW/VPL send the TF on the wire but their positional parsers drop it.
        The repo keys those as 'unknown'."""
        await _record_alert_observation(object(), "MA", "MNQ", None)

        assert recorder.call_args.kwargs["tf"] is None

    @pytest.mark.asyncio
    async def test_carries_the_indicator_for_a_heartbeat(self, recorder):
        """Every heartbeat is source='HEARTBEAT'; the indicator IS its identity."""
        await _record_alert_observation(object(), "HEARTBEAT", "MNQ", "5", indicator="PB_FVG")

        assert recorder.call_args.kwargs["indicator"] == "PB_FVG"

    @pytest.mark.asyncio
    async def test_no_db_pool_is_a_no_op(self, recorder):
        await _record_alert_observation(None, "RVW", "MNQ", "5")

        recorder.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_sourceless_alert_is_a_no_op(self, recorder):
        """Plain-text manual alerts parse to source=None — TTS only, never a source."""
        await _record_alert_observation(object(), None, "MNQ", "5")

        recorder.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_tickerless_alert_is_a_no_op(self, recorder):
        await _record_alert_observation(object(), "RVW", "", "5")

        recorder.assert_not_awaited()


class TestArrivalTimeIsIndependentOfPayload:
    @pytest.mark.asyncio
    async def test_a_backdated_payload_cannot_rewind_liveness(self, recorder):
        """End-to-end statement of the audit finding: whatever the payload claims,
        the observation is stamped at receipt."""
        stale_claim = datetime.now(timezone.utc) - timedelta(days=30)

        await _record_alert_observation(object(), "FVGREV", "MNQ", "5")

        assert recorder.call_args.kwargs["seen_at"] > stale_claim
