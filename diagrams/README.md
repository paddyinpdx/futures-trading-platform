# Keryx Architecture Diagrams

PlantUML sources for design-time documentation of Keryx — the
TradingView-webhook trading platform that brokers with IBKR.

## Contract: mermaid vs. PlantUML

Keryx has two diagram surfaces. They serve different purposes and must
stay in sync where they cover the same flow.

| Surface | Where | Purpose |
|---|---|---|
| **mermaid** | `CLAUDE.md` (Alert Processing, Live vs Backtest, Exit Architecture) | **Orientation.** Compact flowcharts a reader scans in 10 seconds before opening code. Linked from CLAUDE.md so they're always loaded into agent context. |
| **PlantUML** | This directory (`.puml` files) | **Design-time detail.** Full sequence diagrams with participant boxes, broker-truth annotations, per-message colour coding, sidebar notes on edge cases / artifacts / probe results. Opened deliberately when implementing or auditing a flow. |

**Paired-diagram rule:** when a CLAUDE.md mermaid and a `.puml` describe
the same flow, edit them together. Specifically:

| CLAUDE.md mermaid | PlantUML detail |
|---|---|
| Alert Processing | `trade-alert-sequence.puml` |
| Live vs Backtest Architecture | `backtest-sequence.puml` + `live-trading-sequence.puml` |
| Exit Architecture | `ibkr/exits-sequence.puml` |

If a `.puml` changes its core flow, update the matching mermaid (or
delete it if no longer load-bearing). The reverse is more permissive —
mermaids can be tightened/reorganized without forcing puml edits, but
a *structural* change (new path, new participant, new event type)
needs the puml to follow.

## All diagrams

13 files, organized by topic. All refreshed against current code 2026-05-19 (Phase 5 audit pass — see `plans/ibkr-truth-read-model.md` §"Phase 5 audit findings").

### C4 — architecture overview
| File | Description |
|------|-------------|
| `c4-context.puml` | System context: Keryx, TradingView (webhook source), IBKR (broker via ib-gateway), AWS Polly, Pushover, operator. |
| `c4-container.puml` | Container view of the production stack: Caddy + API/WebSocket (single container, WS as asyncio task) + Webhook (separate) + Postgres + Redis + ib-gateway + health monitor. |
| `c4-component.puml` | Architectural component view inside the API container: alert handling / qualification / trading engine / IBKR integration / price layer / events / subscribers / backtesting / data layer / real-time / schedulers. |

### Trade lifecycle — sequences
| File | Description |
|------|-------------|
| `trade-alert-sequence.puml` | TradingView webhook → AlertService → qualifier subscriber → opening subscriber → TradeService → IBKR. The webhook-side of the flow. |
| `live-trading-sequence.puml` | Event-driven alert processing in live mode (paired with backtest-sequence). |
| `backtest-sequence.puml` | Event-driven alert processing in backtest mode — replay from `trade_alerts`/`prices`, identical subscribers. |
| `ibkr/bracket-open-sequence.puml` | Native bracket placement at IBKR. Three trade-originating paths (alert MKT, manual LMT, approval-required deferred LMT) → keryx_orders intent → ib_async placeOrder → openOrder/orderStatus/execDetails event chain → ibkr_orders / ibkr_executions mirrors. |
| `ibkr/exits-sequence.puml` | The 5 exit paths converging on `IBKREventService._reconcile_exit_fill`. Bracket TP fills, bracket STP triggers, Keryx-initiated MKT exit, operator IBKR-mobile close, reconciler self-heal. Closure-check semantics. **Phase 3 target architecture** — see `plans/ibkr-truth-read-model.md`. |
| `ibkr/bracket-edit-from-keryx-sequence.puml` | Keryx-initiated stop/TP modify via `pending_modification` lossless protocol. UPDATEs `keryx_orders` first, then `placeOrder` (modify), then awaits the `openOrder` mirror to clear pending. |
| `ibkr/bracket-edit-from-ibkr-sequence.puml` | Operator IBKR-mobile / TWS edit propagates to Keryx via `openOrderEvent`. R2 reconciler refreshes the broker mirror; `from_ibkr` flag on the trade card surfaces the divergence. |

### Cross-cutting flows
| File | Description |
|------|-------------|
| `event-pubsub-sequence.puml` | Dual event architecture: in-process EventBus + persistence (`events/bus.py`, `events/types.py` — 25+ event types) plus cross-process RedisEventBus (Streams for webhook→api alert handoff, Pub/Sub for ephemeral broadcasts). Subscriber catalog + paired-exit TTS coalescer (Phase-3 Chunk 6). |
| `price-flow-sequence.puml` | Price write side (`IBKRPriceIngestPubService` — 1s poll, 60s flush, 5s downsample buckets) vs read side (`PriceFetchService` — continuous/contract frame separation, rollover offsets) vs backtest replay path (`TimeContext` + event publish). |
| `module-architecture.puml` | Code-level module + class names map across `apps/api/` (routers, services, subscribers, repositories) and `apps/web/` (views, stores, components). Companion to `c4-component.puml` — same shape, more file-level detail. |

## CLAUDE.md ↔ diagrams cross-references

Sections of `CLAUDE.md` that reference specific diagrams (so an edit on
one side prompts the other):

- §"Alert Processing Architecture" — paired with `trade-alert-sequence.puml`
- §"Live vs Backtest Architecture" — paired with `backtest-sequence.puml` / `live-trading-sequence.puml`
- §"Exit Architecture" — paired with `ibkr/exits-sequence.puml` (Phase 3) and `plans/ibkr-truth-read-model.md` (design spec)
- §"`keryx_orders` vs `ibkr_orders`" + §"`trade_exits` writes" — paired with `ibkr/bracket-open-sequence.puml`, `ibkr/exits-sequence.puml`, `ibkr/bracket-edit-from-ibkr-sequence.puml`

## Viewing

### Online (easiest)
Paste `.puml` contents at https://www.plantuml.com/plantuml/uml/.

### VS Code
Install the "PlantUML" extension. Open any `.puml` file and press
`Option+D` to preview.

### Command line
```bash
brew install plantuml
plantuml -tsvg diagrams/**/*.puml
```
