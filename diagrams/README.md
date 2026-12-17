# Keryx Architecture Diagrams

PlantUML diagrams of how Keryx works. Start with the context and container
views, then follow an alert through the sequences.

| File | Shows |
|---|---|
| `c4-context.puml` | Keryx and the external services it talks to |
| `c4-container.puml` | The services in `docker-compose.yml` |
| `c4-component.puml` | The main parts of the API service (`apps/api`) |
| `alert-intake-sequence.puml` | Webhook, Redis Streams and routing by alert source |
| `trade-alert-sequence.puml` | Qualification and trade opening |
| `price-flow-sequence.puml` | Price ingest, price-driven detectors and the event bus |
| `backtest-sequence.puml` | Historical replay through the same event handlers |
| `ibkr/bracket-open-sequence.puml` | Placing an entry with its stop and target |
| `ibkr/bracket-edit-sequence.puml` | Changing a stop or target, from Keryx or from IBKR |
| `ibkr/exits-sequence.puml` | The five ways a live trade is closed |

By default the stack runs against FakeIB, an in-process broker simulator. The
`ibkr/` diagrams describe the order flow as it works against IB Gateway. The
background reconcilers they mention do not run with the simulator.

## Rendering

The C4 diagrams use the C4 library bundled with PlantUML, so no network access
is needed.

```bash
plantuml -tsvg diagrams/*.puml diagrams/ibkr/*.puml
```
