# TWS Integration Tests — ARCHIVED 2026-05-16

**This suite is no longer active.** Files were moved to
`apps/api/tests/archived/tws/`, the pre-commit `tws-coverage` gate was
dismantled, and the `/test:tws` skill was deleted in the same commit.

The decision and the analysis behind it live in:

- `plans/ibkr-architecture-status-2026-05-15.md` §8 — decision rationale.
- `plans/ibkr-test-coverage-baseline.md` — per-test coverage manifest +
  gap analysis to drive the Keryx-layer coverage audit that follows.

In short:

1. Every recent prod incident (trade `884fc701` `transmit=False`,
   `3dc801cd` naked-position, read-your-own-write confirmation oracle,
   callback fixture gap) was **Keryx-side**, not broker-side. The TWS
   suite was built to catch broker-side regressions, but the failure mode
   has been the inverse.
2. IBKR / `ib_async` semantics we depend on are now locked down. Most of
   what these tests verified are historical canaries — facts encoded in
   `diagrams/ibkr/*.puml` and memory entries.
3. The pre-commit gate forced a 3–5 minute live TWS run (or
   `--no-verify`) on every commit touching IBKR-adjacent code. The
   friction was disproportionate to the marginal regression value.
4. Keryx-layer coverage on top of `ib_async` (the `_mock_ibkr` fixture
   in `apps/api/tests/conftest.py` and the API/integration test surface)
   is the next investment — see the follow-up audit queued in the
   planning doc above.

**What's still useful here:** if a future incident points back at
`ib_async` / IBKR semantics, these tests are the cheapest starting
point for a bespoke reproducer. They still compile, the harness still
works (TWS paper on :7497, prod IB gateway off), and the assertions
encode every broker behavior we've empirically verified through May 2026.

Below is the original documentation, preserved verbatim.

---

# TWS Integration Tests

End-to-end tests that exercise the live trading code paths against a **paper**
account on a locally running TWS instance. Pure-mock tests can't catch
wiring/contract bugs between Keryx and the broker (e.g., fill callback drift,
OCA semantics, `bracket_state` CAS races) — these tests can.

**Opt-in only.** Skipped unless `--tws` is passed to pytest. Never run in CI.

## When to run

Run these before merging anything that touches:

- `services/trading/bracket_controller.py`
- `services/trading/trade_service.py` order-placement paths
- `services/ibkr_execution_service.py`
- `brokers/ibkr/client.py` order primitives
- `repositories/{trades,trade_orders_ibkr,trade_executions_ibkr}.py`
- Any IBKR-related migration (`db/migrations/*ibkr*.sql` / `*bracket*.sql` / `*trade_orders*.sql`)

The canonical machine-readable list is `scripts/pre-commit/tws-trigger-paths.txt` — keep both in sync.

Notably **not** in scope (despite touching IBKR concepts): the two
reconciler services (`ibkr_orders_reconciliation_service.py`,
`ibkr_positions_reconciliation_service.py`), `_exit_orchestration.py`, and
`dynamic_level_subscriber.py`. None are exercised by any TWS test; all are
covered by unit/integration tests instead. The TWS gate was over-broad
through 2026-05-15.

Otherwise the unit suite is sufficient.

## Setup (one-time)

1. Stop production IB Gateway:
   ```
   ssh prod 'cd /opt/keryx && docker compose -f docker-compose.prod.yml stop ib-gateway'
   ```
   (Stopping the prod gateway is required because TWS / IB Gateway logins are
   single-session per account. Two gateways logged in at once will fight.)

2. Start TWS locally with your **paper** account. Default API port is `7497`.

3. In TWS: File → Global Configuration → API → Settings:
   - Enable ActiveX and Socket Clients
   - Socket port: `7497`
   - Master API client ID: blank
   - Trusted IP addresses: `127.0.0.1`

## Running

Run from the project root (no `cd` needed — pytest auto-discovers
`apps/api/pytest.ini`):

```bash
# Run the TWS suite (skipped without --tws)
python3 -m pytest apps/api/tests/tws/ --tws -v

# Single test
python3 -m pytest apps/api/tests/tws/test_bracket_lifecycle.py::test_full_lifecycle_from_default_state --tws -v
```

The fixtures auto-skip cleanly if TWS isn't reachable on `127.0.0.1:7497`.

## After running

Restart prod IB Gateway:
```
ssh prod 'cd /opt/keryx && docker compose -f docker-compose.prod.yml start ib-gateway'
```

## What the tests do

Each test:
1. Inserts a trade row via the production INSERT (column defaults apply).
2. Constructs the real `BracketController` + `IBKRExecutionService` wired
   together exactly as `main.py` does.
3. Calls the public bracket API (`submit_bracket`, `request_modify`, etc.).
4. Waits (with timeout) for IBKR to fill / acknowledge.
5. Asserts DB state and broker order state match expectations.
6. Cleans up (cancels open orders, flattens position).

Tests run **serially** — paper account is global state. A `tws_clean` fixture
flattens any residual MES/MNQ position before AND after each test.

## Footprint per run

Each test does ~1 round trip on MES (front month, qty=1), so commissions are
~$5-10 per full run on a paper account (paper commissions are real). Position
size is intentionally tiny — the goal is wiring, not P&L.

## Troubleshooting

- **`ConnectionRefusedError: 7497`**: TWS isn't running, or the API port isn't
  enabled. See setup steps above.
- **`already connected with this client ID`**: another process is using
  client_id 911. Kill it or change `TWS_CLIENT_ID` in `conftest.py`.
- **Tests hang on fill wait**: paper-account fill timing is occasionally slow
  outside RTH. Try during RTH (6:30 AM - 1 PM PT) for snappier behavior.
- **Position left open**: `tws_clean` runs in `finally`, but a hard crash can
  skip it. Manually flatten in TWS before re-running.
