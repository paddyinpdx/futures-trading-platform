"""Unit tests for ``services.ibkr_events``.

Two surfaces under test:

  * ``classify`` — pure table lookup. Tests are table-driven (one assertion
    per IBKR-code class) to lock the rubric down explicitly. When IBKR adds
    a new code, the failing test names the gap.
  * ``record_ibkr_event`` — dispatch chokepoint with side effects (DB,
    Pushover, log lines). Tests pin the contract per ``IbkrEventPolicy``
    permutation using a fake repo and patched ``send_push`` — no DB or
    network.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest

from domain.types import JsonValue
from repositories.ibkr_errors import IbkrErrorInput
from services.ibkr_events import (
    DEFAULT_DEDUPE_WINDOW,
    IbkrEventClass,
    IbkrEventPolicy,
    classify,
    record_ibkr_event,
)


# ---------------------------------------------------------------------------
# classify() — table-driven coverage of every IBKR-code branch
# ---------------------------------------------------------------------------


class TestClassifyOrderRejection:
    @pytest.mark.parametrize("code", [103, 104, 105, 110, 200, 201])
    def test_known_rejection_codes_route_to_rejection(self, code: int) -> None:
        policy = classify(code, "Order rejected — reason: foo")
        assert policy.event_class is IbkrEventClass.ORDER_REJECTION
        assert policy.push_priority == 2
        assert policy.log_level == "error"
        assert policy.persist is True


class TestClassifyOrderLifecycle:
    def test_code_202_routes_to_lifecycle_not_rejection(self) -> None:
        policy = classify(202, "Order Canceled - reason: ...")
        assert policy.event_class is IbkrEventClass.ORDER_LIFECYCLE
        assert policy.push_priority is None
        assert policy.persist is True


class TestClassifyOrderWarning:
    def test_warning_prefix_in_message_routes_to_warning(self) -> None:
        # IBKR code 399 carries advisory notices with "Warning:" prefix.
        msg = "Order Message: Warning: Your order was repriced to avoid crossing..."
        policy = classify(399, msg)
        assert policy.event_class is IbkrEventClass.ORDER_WARNING
        assert policy.push_priority is None

    def test_warning_substring_suppresses_rejection_routing(self) -> None:
        # An order-scoped code that would otherwise be a rejection but
        # carries a "Warning:" prefix should be treated as a warning.
        msg = "Warning: Order will not be transmitted..."
        policy = classify(110, msg)
        # 110 is in rejection codes, but Warning-prefix short-circuits first.
        assert policy.event_class is IbkrEventClass.ORDER_WARNING


class TestClassifyRestartValidationNoise:
    def test_group_name_321_routes_to_silent_persisted_noise(self) -> None:
        # IB Gateway's daily re-auth emits this spurious validation error for
        # non-FA accounts; persist for audit but never push (witnessed
        # 2026-06-10 reqId 1383 at the restart minute).
        msg = "Error validating request.-'bh' : cause - Group name cannot be null"
        policy = classify(321, msg)
        assert policy.event_class is IbkrEventClass.RESTART_VALIDATION_NOISE
        assert policy.push_priority is None
        assert policy.persist is True
        assert policy.log_level == "info"

    def test_other_321_messages_still_page_operator(self) -> None:
        # Only the group-name signature is benign; any other 321 falls through
        # to the UNKNOWN failsafe and pages the operator.
        policy = classify(321, "Error validating request.-'xy' : cause - something real")
        assert policy.event_class is IbkrEventClass.UNKNOWN
        assert policy.push_priority == 2


class TestClassifyConnectivity:
    @pytest.mark.parametrize("code", [1100, 1101, 1300, 2103, 2105])
    def test_connectivity_loss_routes_to_priority2(self, code: int) -> None:
        policy = classify(code, "Connectivity lost")
        assert policy.event_class is IbkrEventClass.CONNECTIVITY
        assert policy.push_priority == 2
        assert policy.log_level == "error"

    @pytest.mark.parametrize("code", [1102, 2104, 2106, 2107, 2108])
    def test_connectivity_restored_routes_to_silent(self, code: int) -> None:
        policy = classify(code, "Connectivity restored")
        assert policy.event_class is IbkrEventClass.CONNECTIVITY_RESTORED
        assert policy.push_priority is None
        assert policy.log_level == "info"


class TestClassifyHeartbeat:
    def test_heartbeat_2158_is_debug_no_persist_no_push(self) -> None:
        policy = classify(2158, "Sec-def data farm connection is OK")
        assert policy.event_class is IbkrEventClass.HEARTBEAT
        assert policy.persist is False
        assert policy.push_priority is None
        assert policy.log_level == "debug"


class TestClassifyUnknown:
    def test_unmapped_code_routes_to_unknown_with_push(self) -> None:
        # A made-up code IBKR has never used — must page the operator
        # so we notice and classify it.
        policy = classify(7777, "Some new IBKR message we have not seen")
        assert policy.event_class is IbkrEventClass.UNKNOWN
        assert policy.push_priority == 2
        assert policy.persist is True


# ---------------------------------------------------------------------------
# record_ibkr_event() — fake repo, patched send_push, real logger
# ---------------------------------------------------------------------------


class _FakeRepo:
    """Structural stand-in satisfying ``services.ibkr_events.IbkrEventSink``.

    Captures append() calls and lets tests pre-program
    recent_push_for_dedupe_key() answers. Avoids the project's testcontainer
    DB so these tests stay unit-scoped.
    """

    def __init__(self) -> None:
        self.appended: list[dict[str, object]] = []
        self.dedupe_response: bool = False

    async def append(self, data: IbkrErrorInput) -> UUID:
        self.appended.append(dict(data))
        return uuid4()

    async def recent_push_for_dedupe_key(self, dedupe_key: str, *, since: datetime) -> bool:
        return self.dedupe_response


@pytest.fixture
def fake_repo() -> _FakeRepo:
    return _FakeRepo()


@pytest.fixture
def push_mock() -> Iterator[AsyncMock]:
    with patch("services.ibkr_events.send_push", new_callable=AsyncMock) as m:
        yield m


@pytest.mark.asyncio
class TestRecordIbkrEventPersistAndPush:
    async def test_priority2_policy_persists_and_pushes(
        self, fake_repo: _FakeRepo, push_mock: AsyncMock
    ) -> None:
        policy = IbkrEventPolicy(
            event_class=IbkrEventClass.ORDER_REJECTION,
            push_priority=2,
            log_level="error",
            persist=True,
        )

        await record_ibkr_event(
            fake_repo,
            policy=policy,
            code=201,
            message="Order rejected — reason: foo",
            req_id=11,
        )

        assert len(fake_repo.appended) == 1
        row = fake_repo.appended[0]
        assert row["ibkr_error_code"] == 201
        assert row["event_class"] == "order_rejection"
        assert row["pushed_at"] is not None
        push_mock.assert_called_once()

    async def test_lifecycle_policy_persists_but_does_not_push(
        self, fake_repo: _FakeRepo, push_mock: AsyncMock
    ) -> None:
        policy = IbkrEventPolicy(
            event_class=IbkrEventClass.ORDER_LIFECYCLE,
            push_priority=None,
            log_level="info",
            persist=True,
        )

        await record_ibkr_event(
            fake_repo,
            policy=policy,
            code=202,
            message="Order Canceled - reason: bracket cascade",
            req_id=11,
        )

        assert len(fake_repo.appended) == 1
        assert fake_repo.appended[0]["pushed_at"] is None
        push_mock.assert_not_called()

    async def test_heartbeat_policy_skips_persist_and_push(
        self, fake_repo: _FakeRepo, push_mock: AsyncMock
    ) -> None:
        policy = IbkrEventPolicy(
            event_class=IbkrEventClass.HEARTBEAT,
            push_priority=None,
            log_level="debug",
            persist=False,
        )

        await record_ibkr_event(
            fake_repo,
            policy=policy,
            code=2158,
            message="Sec-def data farm connection is OK",
            req_id=-1,
        )

        assert fake_repo.appended == []
        push_mock.assert_not_called()


@pytest.mark.asyncio
class TestRecordIbkrEventDedupe:
    async def test_dedupe_match_suppresses_everything(
        self, fake_repo: _FakeRepo, push_mock: AsyncMock
    ) -> None:
        fake_repo.dedupe_response = True
        policy = IbkrEventPolicy(
            event_class=IbkrEventClass.ORDER_MODIFY_STUCK,
            push_priority=2,
            log_level="error",
            persist=True,
        )

        result = await record_ibkr_event(
            fake_repo,
            policy=policy,
            message="Stuck modify on leg abc12345",
            dedupe_key="stuck_leg:abc12345",
        )

        assert result is None
        assert fake_repo.appended == []
        push_mock.assert_not_called()

    async def test_dedupe_miss_writes_and_pushes(
        self, fake_repo: _FakeRepo, push_mock: AsyncMock
    ) -> None:
        fake_repo.dedupe_response = False
        policy = IbkrEventPolicy(
            event_class=IbkrEventClass.ORDER_MODIFY_STUCK,
            push_priority=2,
            log_level="error",
            persist=True,
        )

        result = await record_ibkr_event(
            fake_repo,
            policy=policy,
            message="Stuck modify on leg xyz98765",
            dedupe_key="stuck_leg:xyz98765",
        )

        assert result is not None
        assert len(fake_repo.appended) == 1
        assert fake_repo.appended[0]["dedupe_key"] == "stuck_leg:xyz98765"
        push_mock.assert_called_once()

    async def test_dedupe_window_default_is_15_minutes(self) -> None:
        # Lock the default — operator-tunable but the unit test pins the
        # source of truth so accidental edits to the constant get noticed.
        assert DEFAULT_DEDUPE_WINDOW == timedelta(minutes=15)


@pytest.mark.asyncio
class TestRecordIbkrEventPushFailureSwallowed:
    async def test_push_exception_does_not_propagate(self, fake_repo: _FakeRepo) -> None:
        # Patch send_push to raise — the audit row must still land and
        # the caller must not see an exception.
        with patch(
            "services.ibkr_events.send_push",
            new_callable=AsyncMock,
            side_effect=RuntimeError("pushover unreachable"),
        ):
            policy = IbkrEventPolicy(
                event_class=IbkrEventClass.ORDER_REJECTION,
                push_priority=2,
                log_level="error",
                persist=True,
            )

            # Must not raise.
            result = await record_ibkr_event(
                fake_repo,
                policy=policy,
                code=201,
                message="Order rejected",
                req_id=11,
            )

            assert result is not None
            assert len(fake_repo.appended) == 1


@pytest.mark.asyncio
class TestRecordIbkrEventContext:
    async def test_context_dict_is_passed_through_to_repo(
        self, fake_repo: _FakeRepo, push_mock: AsyncMock
    ) -> None:
        # Repo serializes to JSON; record_ibkr_event passes the dict
        # through unchanged.
        policy = IbkrEventPolicy(
            event_class=IbkrEventClass.UNKNOWN,
            push_priority=2,
            log_level="warning",
            persist=True,
        )
        ctx: dict[str, JsonValue] = {"contract_ticker": "MES", "extra": 42}

        await record_ibkr_event(
            fake_repo,
            policy=policy,
            code=7777,
            message="Unknown code",
            req_id=99,
            context=ctx,
        )

        assert len(fake_repo.appended) == 1
        stored_context = fake_repo.appended[0]["context"]
        # record_ibkr_event passes the dict through unchanged; the repo
        # is the single site responsible for JSON serialization.
        assert stored_context == ctx


@pytest.mark.asyncio
class TestRecordIbkrEventKeryxOrderLinkage:
    async def test_keryx_orders_id_round_trips(
        self, fake_repo: _FakeRepo, push_mock: AsyncMock
    ) -> None:
        leg_id: UUID = uuid4()
        policy = IbkrEventPolicy(
            event_class=IbkrEventClass.ORDER_REJECTION,
            push_priority=2,
            log_level="error",
            persist=True,
        )

        await record_ibkr_event(
            fake_repo,
            policy=policy,
            code=201,
            message="Order rejected",
            req_id=11,
            keryx_orders_id=leg_id,
        )

        assert fake_repo.appended[0]["keryx_orders_id"] == leg_id


@pytest.mark.asyncio
class TestRecordIbkrEventTimezone:
    async def test_pushed_at_is_timezone_aware(
        self, fake_repo: _FakeRepo, push_mock: AsyncMock
    ) -> None:
        # Project rule: all timestamps stored UTC. record_ibkr_event must
        # use tz-aware datetimes so asyncpg writes them correctly.
        policy = IbkrEventPolicy(
            event_class=IbkrEventClass.ORDER_REJECTION,
            push_priority=2,
            log_level="error",
            persist=True,
        )

        await record_ibkr_event(
            fake_repo,
            policy=policy,
            code=201,
            message="x",
            req_id=11,
        )

        pushed_at = fake_repo.appended[0]["pushed_at"]
        assert isinstance(pushed_at, datetime)
        assert pushed_at.tzinfo is timezone.utc
