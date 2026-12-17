# CLAUDE.md

Keryx: alert intake, trade engine and backtester for TradingView alerts.
Read [README.md](README.md) and [docs/architecture.md](docs/architecture.md).

## Rules

- SQL only in `repositories/`, always parameterized.
- Timezones via `utils/time.py`; prices via `PriceFetchService`.
- Log with `utils/logger.py`, never `print`.
- Every open position must have a live protective stop. Orders are GTC.
- Comments explain why, not what.
- After Python changes: `ruff check . --fix && ruff format .`
- API, webhook and web tests run through `scripts/pre-commit/run-tests.sh`.
