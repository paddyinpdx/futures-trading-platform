# Keryx

A futures trading platform built around TradingView alerts. Custom Pine Script
indicators post to a webhook; Keryx stores each alert, qualifies it against
market context, manages the resulting trade, and tells you what happened by
voice and push notification. A backtester replays history through the same code.

> Personal project, shared as a code sample. It is not financial advice and it
> is not ready to trade your money. It runs against a simulated broker by default.

## Screenshots

**Trades plotted against key levels**

![Intraday futures chart with trade entries, exits and labelled price levels](docs/images/trade-chart.png)

**Backtest report** (illustrative historical run, not a performance claim)

![Backtest summary with results by alert source, time of day and day](docs/images/backtest-report.png)

**Open position with its broker brackets**

<img src="docs/images/bracket-position.png" alt="Position card showing targets, stop and two bracket orders" width="520">

## Highlights

- **One code path for live and backtest.** The backtester publishes the same
  events as live trading, so subscribers hold all the trading logic once.
- **Broker safety model.** Every entry is a native bracket order with a
  protective stop. Intent (`keryx_orders`) and broker state (`ibkr_orders`) are
  separate tables, and reconcilers close the gap between them.
- **Layered architecture, checked by tooling.** Import contracts, SQL confined to
  repositories, one API for timezones and one for prices, strict mypy.
- **Heavily tested.** About 3,500 tests, including an integration suite that
  drives the real app against a simulated Interactive Brokers gateway.

## Architecture

```mermaid
flowchart LR
    TV[TradingView<br/>Pine indicators] -->|POST| WH[Webhook]
    WH -->|Redis stream| API[FastAPI app]
    API --> DB[(PostgreSQL)]
    API --> BUS{{Event bus}}
    BUS --> Q[Qualification gates]
    Q --> T[Trade engine]
    T <-->|orders and fills| IB[Interactive Brokers<br/>or FakeIB simulator]
    BUS --> N[Polly TTS / Pushover]
    API -->|WebSocket| UI[React dashboard]
    BT[Backtester] -->|replays history| BUS
```

See [docs/architecture.md](docs/architecture.md) for the design and
[diagrams/](diagrams/) for sequence and component diagrams.

**Stack:** Python 3.13, FastAPI, asyncpg, PostgreSQL 16, Redis, ib_async,
React 19, TypeScript, Vite, Tailwind, Docker Compose.

## Quick start

Requires Docker and Node 20.19 or newer.

```bash
docker compose up -d --build          # database, Redis, API, webhook
(cd apps/web && npm ci && npm run dev) # dashboard on http://localhost:5173
```

A default trading profile is loaded when the database is first created. To add
some demo trades:

```bash
pip install asyncpg
python apps/api/scripts/seed_dummy_trades.py
```

Send an alert the way TradingView would:

```bash
curl -X POST http://localhost:8002/webhook/alert \
  -H 'Content-Type: application/json' \
  -d '{"message": "NWC|123456|MES|pin|bullish|bullish pin bar|6000|6005|5990|6004"}'
```

### Optional integrations

Copy `.envrc.example` to `.envrc`. None of these are needed for the quick start;
without them the API logs that speech and push are unavailable.

| Integration | Used for |
|---|---|
| AWS Polly | Spoken announcements |
| Pushover | Phone notifications |
| IB Gateway | A real or paper broker (`KERYX_FAKE_BROKER=0`) |
| Databento | Historical prices for backtesting (no market data is included) |
| Cloudflare Tunnel | Public webhook URL (`docker compose --profile tunnel up`) |

## Tests

```bash
pip install -r apps/api/requirements.txt
(cd apps/api && pytest tests/unit)
scripts/pre-commit/run-tests.sh        # every suite, using an isolated Docker stack
```

## Layout

| Path | Contents |
|---|---|
| `apps/api` | FastAPI app: routers, services, repositories, domain |
| `apps/webhook` | Small, separate alert intake service |
| `apps/web` | React dashboard |
| `apps/health` | Uptime monitor |
| `indicators` | Pine Script indicators that produce the alerts |
| `db` | Base schema, migrations, seeds |

## Limitations

- The webhook does not authenticate requests. Restrict access before exposing it.
- API authentication (AWS Cognito) is enforced only when
  `KERYX_ENVIRONMENT=production`. Do not expose the API otherwise.
- Price-driven features (native detectors, price-based exits) need a live price
  feed from a broker connection.

## License

[MIT](LICENSE), except files that carry their own license header: the linear
regression channel and shared library indicators (MPL 2.0) and the adaptive RSI
indicator (CC BY-NC-SA 4.0).
