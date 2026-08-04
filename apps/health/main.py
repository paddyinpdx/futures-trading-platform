"""
Keryx Health Monitor — Proactive push notifications for system health.

Periodically checks health indicators and sends push notifications via Pushover
when status transitions occur (healthy→unhealthy or unhealthy→healthy).

Market-awareness comes from the API's /health response (is_trading_day),
which uses pandas_market_calendars as the single source of truth.
"""

import asyncio
import os
from dataclasses import dataclass
from enum import Enum

import httpx

from shared import log_error, log_info, log_warning

# ---------------------------------------------------------------------------
# Configuration from environment
# ---------------------------------------------------------------------------

API_INTERNAL_URL = os.environ.get("API_INTERNAL_URL", "http://api:8000")
WEBHOOK_PUBLIC_URL = os.environ.get("WEBHOOK_PUBLIC_URL", "https://alerts.keryx.io")
# The webhook origin inside the compose network — the cross-check that tells a Cloudflare
# tunnel blip (public URL 530/502 but origin up) apart from an actually-dead webhook app.
WEBHOOK_INTERNAL_URL = os.environ.get("WEBHOOK_INTERNAL_URL", "http://webhook:8001")
PUSHOVER_APP_TOKEN = os.environ.get("PUSHOVER_APP_TOKEN_HEALTH", "")
PUSHOVER_USER_KEY = os.environ.get("PUSHOVER_USER_KEY", "")
CHECK_INTERVAL = int(os.environ.get("CHECK_INTERVAL", "15"))
FAILURE_THRESHOLD = int(os.environ.get("FAILURE_THRESHOLD", "2"))
HTTP_TIMEOUT = 10.0

# Comma-separated monitor names to skip. Local dev sets "IBKR": the FakeIB sim
# reports no ticker prices, so check_ibkr can never pass and would alert forever.
DISABLED_MONITORS = {
    name.strip() for name in os.environ.get("DISABLED_MONITORS", "").split(",") if name.strip()
}

# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------


class Status(str, Enum):
    HEALTHY = "healthy"
    UNHEALTHY = "unhealthy"


@dataclass
class MonitorState:
    name: str
    status: Status = Status.HEALTHY
    consecutive_failures: int = 0
    last_alerted_status: Status | None = None
    last_failure_reason: str = ""


# ---------------------------------------------------------------------------
# Health checks
# ---------------------------------------------------------------------------


async def check_api(client: httpx.AsyncClient) -> tuple[bool, str]:
    """Check Keryx API health."""
    return await _probe(client, f"{API_INTERNAL_URL}/health")


async def check_ibkr(client: httpx.AsyncClient) -> tuple[bool, str]:
    """Check IBKR connectivity via API health endpoint."""
    try:
        resp = await client.get(f"{API_INTERNAL_URL}/health")
        if resp.status_code != 200:
            return False, f"API returned HTTP {resp.status_code}"

        data = resp.json()
        ibkr = data.get("ibkr")
        if ibkr is None:
            return False, "IBKR client not initialized"
        if not ibkr.get("connected"):
            return False, "IBKR disconnected"

        # Check that subscribed tickers have prices
        tickers = ibkr.get("tickers", {})
        missing = [t for t, status in tickers.items() if not status]
        if missing:
            return False, f"price missing for {', '.join(missing)}"

        return True, ""
    except httpx.TimeoutException:
        return False, "API request timed out"
    except httpx.ConnectError:
        return False, "API connection refused"
    except Exception as e:
        return False, str(e)


async def notify_tv_alert_staleness(client: httpx.AsyncClient, fired: set[tuple[str, str]]) -> None:
    """Fire TTS + a P1 push once per (alert, ticker) that goes STALE in the unified
    coverage registry, and re-arm when it recovers.

    Per-(alert, ticker) dedup — not a coarse any-bad latch — so a second alert failing
    while the first is still down still notifies. State is in-memory (`fired`): a restart
    re-sends, which is fine (staleness is rare and self-clearing). Inherited alerts are
    skipped — they only ever mirror their scheduled sibling, so paging them would double
    every real failure. (alert, ticker) pairs the operator muted on the coverage tab
    (`notify=False`) are skipped too — a deliberately-disabled indicator isn't a failure to
    page. Called only while the market is open (holiday-safe).
    """
    try:
        resp = await client.get(f"{API_INTERNAL_URL}/alerts/coverage")
        if resp.status_code != 200:
            log_warning(f"coverage check: HTTP {resp.status_code}")
            return
        records = resp.json().get("coverage", [])
    except Exception as e:
        log_warning(f"coverage check failed: {e}")
        return

    # (alert, ticker) pairs the operator muted on the coverage tab (notify=False) never page
    # — they may be temporarily disabled indicators the operator doesn't care are yellow/red.
    # Collect them so an already-fired mute is dropped from `fired` silently, no recovery push.
    muted = {
        (str(r.get("alert", "?")), str(r.get("ticker", "?")))
        for r in records
        if r.get("notify") is False
    }

    stale: dict[tuple[str, str], str] = {}
    for r in records:
        if r.get("status") != "stale" or r.get("attestation") == "inherited":
            continue
        key = (str(r.get("alert", "?")), str(r.get("ticker", "?")))
        if key in muted:
            continue
        max_age = r.get("max_age_min")
        stale[key] = f"{r.get('age_min')}m old" + (f" (max {max_age}m)" if max_age else "")

    # Drop muted pairs that were already firing without a recovery push — muting is not a
    # recovery. (A key not in `stale` that IS still stale-but-muted must not read as fixed.)
    for key in list(fired):
        if key in muted:
            fired.discard(key)

    for key, reason in stale.items():
        if key not in fired:
            alert, ticker = key
            await send_push(
                client, f"[Keryx] TV alert {alert} on {ticker} is stale: {reason}", priority=1
            )
            await send_tts(client, f"{alert} on {ticker} is stale")
            log_warning(f"TV alert stale: {alert} on {ticker} — {reason}")
            fired.add(key)

    for key in list(fired):
        if key not in stale:
            alert, ticker = key
            await send_push(client, f"[Keryx] TV alert {alert} on {ticker} recovered")
            await send_tts(client, f"{alert} on {ticker} recovered")
            log_info(f"TV alert recovered: {alert} on {ticker}", "✅")
            fired.discard(key)


async def _probe(client: httpx.AsyncClient, url: str) -> tuple[bool, str]:
    """GET `url/health`-style endpoint; (True, "") on 200, else (False, reason)."""
    try:
        resp = await client.get(url)
        if resp.status_code != 200:
            return False, f"HTTP {resp.status_code}"
        return True, ""
    except httpx.TimeoutException:
        return False, "request timed out"
    except httpx.ConnectError:
        return False, "connection refused"
    except Exception as e:
        return False, str(e)


async def check_webhook(client: httpx.AsyncClient) -> tuple[bool, str]:
    """Check the alerts webhook through its **public** Cloudflare URL — the same path
    TradingView delivers on — so a tunnel/DNS outage surfaces, not just an app crash.

    On a public-probe failure, cross-check the internal origin. If the origin answers but
    the public URL doesn't, the webhook app is up and the Cloudflare tunnel is the fault
    (the 530/1033 and 502 flap) — the reason says so, so the page tells you which half
    broke. Both down = the webhook itself. Either way TradingView can't reach us, so both
    still page; the label just localizes the fault.
    """
    public_ok, public_reason = await _probe(client, f"{WEBHOOK_PUBLIC_URL}/health")
    if public_ok:
        return True, ""
    origin_ok, _ = await _probe(client, f"{WEBHOOK_INTERNAL_URL}/health")
    if origin_ok:
        return False, f"tunnel down (webhook up internally): {public_reason}"
    return False, f"webhook down: {public_reason}"


# ---------------------------------------------------------------------------
# Notifications
# ---------------------------------------------------------------------------

PUSHOVER_API_URL = "https://api.pushover.net/1/messages.json"


async def send_tts(client: httpx.AsyncClient, message: str) -> None:
    """Announce health transition via TTS. Silently fails if API is unreachable."""
    try:
        resp = await client.post(
            f"{API_INTERNAL_URL}/tts/announce",
            json={"message": message},
            timeout=5.0,
        )
        if resp.status_code == 200:
            log_info(f"TTS sent: {message}", "🔊")
        else:
            log_warning(f"TTS failed: HTTP {resp.status_code}")
    except Exception:
        pass  # API may be down — push notification is the fallback


async def send_push(client: httpx.AsyncClient, message: str, priority: int = 0) -> None:
    """Send push notification via Pushover. `priority=1` is a high-priority (P1) push."""
    if not PUSHOVER_APP_TOKEN or not PUSHOVER_USER_KEY:
        log_warning(f"Pushover not configured, would send: {message}")
        return

    try:
        resp = await client.post(
            PUSHOVER_API_URL,
            data={
                "token": PUSHOVER_APP_TOKEN,
                "user": PUSHOVER_USER_KEY,
                "title": "Keryx Health",
                "message": message,
                "priority": priority,
            },
            timeout=10.0,
        )
        if resp.status_code == 200:
            log_info(f"Push sent: {message}", "📱")
        else:
            log_error(f"Pushover API error: HTTP {resp.status_code} — {resp.text}")
    except Exception as e:
        log_error(f"Failed to send push notification: {e}")


# ---------------------------------------------------------------------------
# Monitor configuration
# ---------------------------------------------------------------------------

# Always-on monitors: checked regardless of market status
_ALWAYS_ON = {
    "Keryx API": check_api,
    "Alerts Webhook": check_webhook,
}

# Market-hours monitors: only checked when is_market_open is true. TV-alert coverage is
# NOT here — it uses per-(alert, ticker) dedup, not the binary per-monitor model, so it
# runs as a dedicated notifier in the main loop.
_MARKET_HOURS = {
    "IBKR": check_ibkr,
}

ALWAYS_ON_MONITORS = {k: v for k, v in _ALWAYS_ON.items() if k not in DISABLED_MONITORS}
MARKET_HOURS_MONITORS = {k: v for k, v in _MARKET_HOURS.items() if k not in DISABLED_MONITORS}

ALL_MONITORS = {**ALWAYS_ON_MONITORS, **MARKET_HOURS_MONITORS}


# ---------------------------------------------------------------------------
# Check runner
# ---------------------------------------------------------------------------


async def get_market_open_status(client: httpx.AsyncClient) -> bool | None:
    """Get is_market_open from the API health endpoint.

    Returns None if the API is unreachable (checks will still run for always-on monitors).
    """
    try:
        resp = await client.get(f"{API_INTERNAL_URL}/health")
        if resp.status_code == 200:
            return bool(resp.json().get("is_market_open", False))
    except Exception:
        pass
    return None


async def run_checks(
    states: dict[str, MonitorState],
    client: httpx.AsyncClient,
    is_market_open: bool,
) -> None:
    """Run health checks and handle state transitions."""
    # Determine which monitors to run
    monitors_to_run = dict(ALWAYS_ON_MONITORS)
    if is_market_open:
        monitors_to_run.update(MARKET_HOURS_MONITORS)

    results = await asyncio.gather(
        *[fn(client) for fn in monitors_to_run.values()],
        return_exceptions=True,
    )

    for (name, _fn), result in zip(monitors_to_run.items(), results, strict=True):
        state = states[name]

        if isinstance(result, BaseException):
            healthy, reason = False, f"exception: {result}"
        else:
            healthy, reason = result

        if healthy:
            state.consecutive_failures = 0

            if state.status == Status.UNHEALTHY:
                # Recovery transition
                state.status = Status.HEALTHY
                if state.last_alerted_status == Status.UNHEALTHY:
                    await send_push(client, f"[Keryx] {name} recovered")
                    await send_tts(client, f"{name} recovered")
                    state.last_alerted_status = Status.HEALTHY
                log_info(f"{name}: recovered", "✅")
        else:
            state.consecutive_failures += 1
            state.last_failure_reason = reason

            if state.consecutive_failures >= FAILURE_THRESHOLD and state.status == Status.HEALTHY:
                # Failure transition
                state.status = Status.UNHEALTHY
                await send_push(client, f"[Keryx] {name} is down: {reason}")
                if name != "Keryx API":
                    await send_tts(client, f"{name} is down: {reason}")
                state.last_alerted_status = Status.UNHEALTHY
                log_warning(f"{name}: UNHEALTHY — {reason}")
            elif state.status == Status.UNHEALTHY:
                # Still unhealthy — log but don't re-alert
                log_warning(f"{name}: still unhealthy ({state.consecutive_failures}) — {reason}")
            else:
                # Transient failure, not yet at threshold
                log_info(
                    f"{name}: failure {state.consecutive_failures}/{FAILURE_THRESHOLD} — {reason}",
                    "⏳",
                )


async def main() -> None:
    """Main monitor loop."""
    log_info("Keryx Health Monitor starting", "🏥")
    log_info(f"Config: interval={CHECK_INTERVAL}s, threshold={FAILURE_THRESHOLD}")

    states: dict[str, MonitorState] = {name: MonitorState(name=name) for name in ALL_MONITORS}

    if PUSHOVER_APP_TOKEN and PUSHOVER_USER_KEY:
        log_info("Pushover configured", "📱")
    else:
        log_warning("Pushover not configured (push notifications disabled)")

    was_market_closed = False
    tv_alert_fired: set[tuple[str, str]] = set()

    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        while True:
            # Ask the API if the market is currently open
            is_market_open = await get_market_open_status(client)

            if is_market_open is None:
                # API unreachable — run always-on checks (which will catch API being down)
                await run_checks(states, client, is_market_open=False)
                was_market_closed = False
            elif not is_market_open:
                # Market closed — only run always-on monitors
                if not was_market_closed:
                    log_info("Market closed — only checking API & Webhook", "🌙")
                    was_market_closed = True
                await run_checks(states, client, is_market_open=False)
            else:
                if was_market_closed:
                    log_info("Market open — running all checks", "☀️")
                    was_market_closed = False
                    # Reset failure counts to avoid stale transitions
                    for state in states.values():
                        state.consecutive_failures = 0
                await run_checks(states, client, is_market_open=True)
                await notify_tv_alert_staleness(client, tv_alert_fired)

            await asyncio.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    asyncio.run(main())
