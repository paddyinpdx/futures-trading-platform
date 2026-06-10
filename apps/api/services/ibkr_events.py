"""IBKR-event classifier and single dispatch chokepoint.

Phase 1 of the observability refactor (`plans/ibkr-event-observability.md`).
Provides one place to ask "what kind of IBKR-derived event is this and what
should we do with it?" so the six historical fan-out paths can collapse to a
single rubric over time.

Two halves:

  * ``classify(code, message, req_id)`` maps an ``ib_async.errorEvent`` to an
    ``IbkrEventPolicy`` (event class + push priority + log level + persist
    flag). Pure function; pure table lookup with one substring check.
  * ``record_ibkr_event(repo, policy=..., ...)`` is the single async helper
    that turns a policy into side effects: persist to ``ibkr_errors``
    (with the post-migration-146 columns populated), emit a log line at
    the policy's level, and send a Pushover push when the policy says so.
    Restart-safe dedupe lives here too, scoped by ``dedupe_key``.

Callers that don't originate from ``errorEvent`` (the stuck-pending poll,
the positions reconciler, the exit-finalize-failure path, the bracket
controller's CRITICAL sites) construct an ``IbkrEventPolicy`` directly and
hand it to ``record_ibkr_event`` — they bypass ``classify``.

Phase 1 in this commit lands the module and tests; consumer migration of the
six paths follows in later commits per the migration ladder in the plan.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Literal, Optional, Protocol, assert_never
from uuid import UUID

from domain.types import JsonValue
from repositories.ibkr_errors import IbkrErrorInput
from services.pushover_service import send_push
from utils.logger import log_debug, log_error, log_info, log_warning

LogLevel = Literal["debug", "info", "warning", "error"]


class IbkrEventSink(Protocol):
    """Narrow shape ``record_ibkr_event`` needs from the underlying repository.

    Structural-typing surface so unit tests can supply a fake without
    inheriting from ``IbkrErrorRepository``. ``IbkrErrorRepository`` already
    satisfies it; the Protocol just documents the dependency boundary.
    """

    async def append(self, data: IbkrErrorInput) -> UUID: ...
    async def recent_push_for_dedupe_key(self, dedupe_key: str, *, since: datetime) -> bool: ...


class IbkrEventClass(str, Enum):
    """Discriminator persisted to ``ibkr_errors.event_class``.

    The IBKR-derived values are emitted by ``classify`` from
    ``ib_async.errorEvent``. The Keryx-emitted values come from internal
    code paths that don't originate from IBKR (stuck-pending poll, position
    reconciler, exit-finalize failure, bracket controller). ``UNKNOWN`` is
    the failsafe for unmapped error codes.
    """

    # IBKR-derived (classify() emits these)
    ORDER_REJECTION = "order_rejection"
    ORDER_LIFECYCLE = "order_lifecycle"
    ORDER_WARNING = "order_warning"
    RESTART_VALIDATION_NOISE = "restart_validation_noise"
    CONNECTIVITY = "connectivity"
    CONNECTIVITY_RESTORED = "connectivity_restored"
    HEARTBEAT = "heartbeat"

    # Keryx-emitted (callers construct policies directly)
    ORDER_MODIFY_STUCK = "order_modify_stuck"
    POSITION_RECONCILIATION = "position_reconciliation"
    EXIT_FINALIZE_FAILURE = "exit_finalize_failure"
    BRACKET_CRITICAL = "bracket_critical"

    # Failsafe
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class IbkrEventPolicy:
    """How an event should be recorded.

    ``push_priority``: ``None`` suppresses Pushover delivery; ``0``/``1``/``2``
    map to the Pushover priorities (2 = siren + ack required).
    ``persist``: when ``False``, ``record_ibkr_event`` skips the DB write.
    Only the ``HEARTBEAT`` policy uses ``persist=False`` today — high-volume
    farm-OK heartbeats are pure noise.
    """

    event_class: IbkrEventClass
    push_priority: Optional[int]
    log_level: LogLevel
    persist: bool


# ---------- code → class lookups ----------
#
# Sources for the codes below:
#   * Order-scoped rejections (1xx–2xx, <2000): IBKR error reference,
#     observed in production.
#   * Lifecycle 202: bracket-cascade + operator cancel, every session-end
#     cleanup. Already filtered today as BENIGN_ORDER_EVENT_CODES.
#   * Connectivity 11xx, 21xx: IBKR system messages.
#   * Heartbeat 2158: sec-def data farm heartbeat — bursts at multiple/sec.
#
# When IBKR introduces a new code we haven't classified, classify() routes
# it to UNKNOWN with a priority-2 push as a failsafe — the operator finds
# out, we add the code to the right set.

# 202 is intentionally NOT here — it's a lifecycle event, see _ORDER_LIFECYCLE_CODES.
_ORDER_REJECTION_CODES: frozenset[int] = frozenset(
    {
        103,  # Duplicate Order Id
        104,  # Cannot modify a filled order
        105,  # Order being modified does not match original order
        110,  # Price does not conform to the minimum price variation
        200,  # No security definition has been found for the request
        201,  # Order rejected
    }
)

_ORDER_LIFECYCLE_CODES: frozenset[int] = frozenset({202})

# Connectivity-loss codes that the operator MUST know about — trade safety
# depends on the broker connection. CONNECTIVITY_RESTORED is informational.
_CONNECTIVITY_LOST_CODES: frozenset[int] = frozenset(
    {
        1100,  # Connectivity between IB and TWS has been lost
        1101,  # Restored — data lost (worth telling the operator)
        1300,  # TWS socket port has been reset
        2103,  # Market-data farm disconnected
        2105,  # Historical-data farm disconnected
    }
)

_CONNECTIVITY_RESTORED_CODES: frozenset[int] = frozenset(
    {
        1102,  # Restored — data maintained
        2104,  # Market-data farm connected
        2106,  # Historical-data farm connected
        2107,  # Historical-data farm inactive but available
        2108,  # Market-data farm inactive but available
    }
)

# Codes worth logging at debug only — high volume, no operator value.
_HEARTBEAT_CODES: frozenset[int] = frozenset({2158})

# Treat session-scoped errorEvents (req_id <= 0) outside the connectivity
# / heartbeat tables as UNKNOWN — better to over-alert than to silently
# drop something like a fresh code IBKR adds.

# Pre-built policies — small, frozen, shared.
_POLICY_REJECTION = IbkrEventPolicy(
    event_class=IbkrEventClass.ORDER_REJECTION,
    push_priority=2,
    log_level="error",
    persist=True,
)
_POLICY_LIFECYCLE = IbkrEventPolicy(
    event_class=IbkrEventClass.ORDER_LIFECYCLE,
    push_priority=None,
    log_level="info",
    persist=True,
)
_POLICY_WARNING = IbkrEventPolicy(
    event_class=IbkrEventClass.ORDER_WARNING,
    push_priority=None,
    log_level="info",
    persist=True,
)
_POLICY_CONNECTIVITY = IbkrEventPolicy(
    event_class=IbkrEventClass.CONNECTIVITY,
    push_priority=2,
    log_level="error",
    persist=True,
)
_POLICY_CONNECTIVITY_RESTORED = IbkrEventPolicy(
    event_class=IbkrEventClass.CONNECTIVITY_RESTORED,
    push_priority=None,
    log_level="info",
    persist=True,
)
_POLICY_HEARTBEAT = IbkrEventPolicy(
    event_class=IbkrEventClass.HEARTBEAT,
    push_priority=None,
    log_level="debug",
    persist=False,
)
# IB Gateway's daily re-auth re-validates the account's order/FA config and
# emits a spurious code-321 "Group name cannot be null" for non-FA accounts
# (witnessed 2026-06-10, reqId 1383, at the exact restart minute, with no
# socket-drop connectivity codes around it). Keryx never sets ocaGroup/faGroup
# on its native-bracket orders, so this exact message is ALWAYS the restart
# artifact and never a real rejection. Persist for the audit trail; no push.
_POLICY_RESTART_VALIDATION_NOISE = IbkrEventPolicy(
    event_class=IbkrEventClass.RESTART_VALIDATION_NOISE,
    push_priority=None,
    log_level="info",
    persist=True,
)
_POLICY_UNKNOWN = IbkrEventPolicy(
    event_class=IbkrEventClass.UNKNOWN,
    push_priority=2,
    log_level="warning",
    persist=True,
)


def classify(code: int, message: str) -> IbkrEventPolicy:
    """Map an ``ib_async.errorEvent`` (code, message) to a recording policy.

    Order of checks matters: lifecycle / connectivity / heartbeat tables
    short-circuit before the restart-noise and "Warning:" substring tests,
    which short-circuit before the rejection-code table, which falls through
    to UNKNOWN. The UNKNOWN failsafe over-alerts on purpose — a new IBKR code
    page-2s the operator until we classify it.

    ``req_id`` is intentionally not a parameter: classification is a pure
    function of code + message body. The caller still carries ``req_id``
    forward to ``record_ibkr_event`` for the audit row + push context.
    """
    if code in _ORDER_LIFECYCLE_CODES:
        return _POLICY_LIFECYCLE
    if code in _CONNECTIVITY_LOST_CODES:
        return _POLICY_CONNECTIVITY
    if code in _CONNECTIVITY_RESTORED_CODES:
        return _POLICY_CONNECTIVITY_RESTORED
    if code in _HEARTBEAT_CODES:
        return _POLICY_HEARTBEAT
    if code == 321 and "Group name cannot be null" in message:
        return _POLICY_RESTART_VALIDATION_NOISE
    if "Warning:" in message:
        return _POLICY_WARNING
    if code in _ORDER_REJECTION_CODES:
        return _POLICY_REJECTION
    return _POLICY_UNKNOWN


# ---------- record_ibkr_event ----------

# Dedupe window for restart-safe per-class suppression. The query that
# enforces it is ``IbkrErrorRepository.recent_push_for_dedupe_key``.
DEFAULT_DEDUPE_WINDOW = timedelta(minutes=15)


async def record_ibkr_event(
    repo: IbkrEventSink,
    *,
    policy: IbkrEventPolicy,
    message: str,
    code: Optional[int] = None,
    req_id: Optional[int] = None,
    keryx_orders_id: Optional[UUID] = None,
    dedupe_key: Optional[str] = None,
    dedupe_window: timedelta = DEFAULT_DEDUPE_WINDOW,
    context: Optional[dict[str, JsonValue]] = None,
    push_title: Optional[str] = None,
    push_message: Optional[str] = None,
    push_retry: int = 60,
    push_expire: int = 1800,
    push_sound: str = "siren",
) -> Optional[UUID]:
    """Persist + log + push one IBKR-derived event per ``policy``.

    Returns the inserted ``ibkr_errors`` row id when the row was written,
    else ``None`` (dedupe-suppressed or ``policy.persist=False``).

    Behavior, in order:

    1. If ``dedupe_key`` is set AND ``policy.push_priority`` is set,
       check ``ibkr_errors`` for a row with the same key whose ``pushed_at``
       falls inside ``dedupe_window``. If found, suppress everything (no
       log, no persist, no push) and return ``None``. Dedupe is the
       restart-safe replacement for the in-process sets that paths #2 / #4
       use today.
    2. Emit a log line at ``policy.log_level``. The log line goes through
       even on suppression of push (e.g., ORDER_LIFECYCLE persists silently
       but still logs at info).
    3. If ``policy.persist``, INSERT a row into ``ibkr_errors``. The
       ``pushed_at`` column is populated only when the push is going to
       fire; otherwise it stays NULL so the dedupe predicate ignores it.
    4. If ``policy.push_priority`` is not None, send a Pushover message
       at that priority.

    Push delivery failure is logged via ``log_error`` and swallowed; an
    audit row is preferable to a re-raised exception that backs up the
    asyncio loop.
    """
    if dedupe_key is not None and policy.push_priority is not None:
        since = datetime.now(timezone.utc) - dedupe_window
        if await repo.recent_push_for_dedupe_key(dedupe_key, since=since):
            return None

    _log_for_policy(policy.log_level, code, message, dedupe_key)

    inserted_id: Optional[UUID] = None
    pushed_at: Optional[datetime] = (
        datetime.now(timezone.utc) if policy.push_priority is not None else None
    )

    if policy.persist:
        inserted_id = await repo.append(
            {
                "ibkr_error_code": code if code is not None else 0,
                "ibkr_error_message": message,
                "ibkr_order_id": req_id,
                "keryx_orders_id": keryx_orders_id,
                "context": context,
                "event_class": policy.event_class.value,
                "pushed_at": pushed_at,
                "dedupe_key": dedupe_key,
            }
        )

    if policy.push_priority is not None:
        try:
            await send_push(
                title=push_title or f"IBKR: {policy.event_class.value}",
                message=push_message or message,
                channel="trades",
                priority=policy.push_priority,
                retry=push_retry,
                expire=push_expire,
                sound=push_sound,
            )
        except Exception as e:  # noqa: BLE001 — never block the loop on push
            log_error(f"record_ibkr_event: push send failed ({policy.event_class.value}): {e}")

    return inserted_id


def _log_for_policy(
    level: LogLevel, code: Optional[int], message: str, dedupe_key: Optional[str]
) -> None:
    tag = f"code={code} " if code is not None else ""
    key = f" dedupe={dedupe_key}" if dedupe_key else ""
    line = f"ibkr_event: {tag}{message!r}{key}"
    if level == "debug":
        log_debug(line)
    elif level == "info":
        log_info(line)
    elif level == "warning":
        log_warning(line)
    elif level == "error":
        log_error(line)
    else:
        assert_never(level)
