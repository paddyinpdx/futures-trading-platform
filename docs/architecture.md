# Architecture

## Alert flow

The webhook service only validates and queues alerts on a Redis stream, so
intake stays up while the API restarts. The API consumes the stream and routes
each alert by its source:

| Kind | Effect |
|---|---|
| Trade alert | Stored, qualified against market context, may open a trade |
| Context alert | Updates levels, zones and gaps used by qualification |
| Advisory alert | Announced only; never opens a trade |

Qualification is a set of toggleable binary gates configured per trading profile.

## Live and backtest

Live trading and backtesting publish the same events to the same subscribers.
They differ only in where data comes from: live reads the database and a price
feed, while a backtest preloads history into a time context and replays it.
Backtest rows are isolated by `backtest_run_id`.

## Orders and exits

- All orders are GTC, so protection never expires at a session close.
- Each entry is a native bracket (parent, stop, target). Multi-contract trades
  are split into parallel brackets, one per target. No OCA groups.
- Once an order is placed, the broker is the source of truth.
- `keryx_orders` records intent and is written by Keryx actions.
  `ibkr_orders` mirrors the broker and is written by broker event handlers.
  Writing broker state back into intent would hide rejected modifications.
- Exit rows are written from fills, not from the decision to exit. A trade is
  closed only when every leg is terminal at the broker.

## Conventions

- Timestamps are stored in UTC. Conversions go through `utils/time.py`.
- A trading day runs 15:00 to 15:00 US Pacific.
- Prices are stored per futures contract. `PriceFetchService` converts to the
  back-adjusted continuous frame that TradingView alerts use.
- SQL lives only in `repositories/`.
- Layering is routers and subscribers, then services, repositories, domain.
