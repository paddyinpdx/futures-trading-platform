# Keryx Trading Validation System

Validate your TradingView indicators with simulated 0DTE SPX options trading.

[![Documentation](https://img.shields.io/badge/docs-localhost:3000-blue)](http://localhost:3000)

## Quick Links

- **[📚 Full Documentation](http://localhost:3000)** - Comprehensive guides and reference
- **[🚀 Quick Start Guide](http://localhost:3000/getting-started/quick-start)** - Get running in 5 minutes
- **[📊 Dashboard](http://localhost:5173)** - Web UI for monitoring trades

## What is Keryx?

Keryx receives alerts from TradingView indicators and validates them through simulated 0DTE SPX options trading. Track win rates, P&L, and optimize your trading strategies with realistic market conditions.

**Key Features:**
- 🎯 Real-time signal validation with confidence scoring
- 📈 Simulated 0DTE SPX options trading
- 🔄 Live Schwab API integration for real pricing
- 📊 React dashboard with WebSocket updates
- 🔊 TTS audio alerts
- 📉 Backtesting engine
- ⏪ Replay mode with historical data
- 📱 Advanced trade management (breakeven, trailing stops, time decay)

## Quick Start

```bash
# 1. Clone and setup
git clone <repo>
cd keryx

# 2. Configure secrets (see docs for details)
cp .envrc.template .envrc
# Edit .envrc with your credentials
direnv allow

# 3. Start services
docker-compose -f docker-compose.yml -f docker-compose.local.yml up -d

# 4. Open dashboard
open http://localhost:5173

# 5. View documentation
cd docs-site && npm start
```

**Full setup guide:** [http://localhost:3000/getting-started/quick-start](http://localhost:3000/getting-started/quick-start)

## Documentation

This README is intentionally minimal. **All documentation has moved to Docusaurus.**

### View Docs Locally

```bash
cd docs-site
npm install  # First time only
npm start    # Opens http://localhost:3000
```

### Documentation Structure

- **Getting Started** - Installation, configuration, quick start
- **Core Concepts** - Architecture, trading logic, market tax framework
- **Integration** - TradingView, Schwab API, adding indicators
- **Features** - Dashboard, backtesting, replay mode, trade management
- **Reference** - API endpoints, database schema, alert formats
- **Guides** - Troubleshooting, development workflow, testing

## Architecture

```
┌─────────────────┐     ┌─────────────────┐     ┌─────────────────┐
│  TradingView    │────▶│     Keryx       │────▶│   PostgreSQL    │
│  Indicators     │     │  (FastAPI)      │     │   (Storage)     │
│                 │     │                 │     │                 │
│  - KDLI         │     │  - Alert Parser │     │  - Alerts       │
│  - PB Reversals │     │  - TTS          │     │  - Trades       │
│  - MPKL         │     │  - Trading Sim  │     │  - Levels       │
└─────────────────┘     └─────────────────┘     └─────────────────┘
```

See [Architecture Documentation](http://localhost:3000/core-concepts/architecture) for details.

## Services

| Service | Port | Description |
|---------|------|-------------|
| Web UI | 5173 | React dashboard |
| API | 8000 | FastAPI server (webhooks, REST) |
| WebSocket | 8001 | Real-time updates, audio |
| PostgreSQL | 5440 | Database |
| Theta Terminal | 25510 | Historical options data |

## Contributing

See [Development Workflow](http://localhost:3000/guides/development) in the documentation.

## License

Private project.

---

**For complete documentation, setup guides, and troubleshooting:**  
👉 **[localhost:3000](http://localhost:3000)**
