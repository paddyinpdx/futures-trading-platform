# Keryx Trading Validation System

A system for validating TradingView indicator signals using simulated 0DTE SPX options trading.

## Overview

Keryx receives alerts from TradingView indicators, enriches confidence scores based on market context (levels, zones), and validates signal quality through 0DTE SPX options trading. The system includes a React web dashboard for real-time monitoring and trade management.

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

## Code Architecture

Keryx features a clean, modular architecture with shared trading logic:

```
Shared Modules:
├─ pnl_calculator.py      → P&L calculations
├─ exit_checker.py        → Exit condition logic (breakeven, trailing, etc.)
└─ signal_qualifier.py    → Signal qualification and confidence scoring

Core Components:
├─ TradeManager           → Live trading (uses shared modules)
├─ backtest_day()         → Backtesting (uses shared modules)
└─ FastAPI endpoints      → REST API and WebSocket server
```

**Recent Improvements** (December 2025):
- Eliminated ~120 lines of duplicate code between live trading and backtesting
- Single source of truth for P&L calculations and exit conditions
- Comprehensive characterization tests for regression detection
- Better naming: `SignalQualifier`, `TradeManager` (previously `EnrichmentEngine`, `TradingEngine`)

See `apps/tts-service/REFACTOR_SUMMARY.md` for complete refactoring details.

## Features

- **Web Dashboard**: React-based UI with real-time monitoring and trade management
- **Signal Reception**: Webhook endpoint for TradingView alerts
- **Signal Qualification**: Confidence scoring using market context (levels, zones, patterns)
- **TTS Alerts**: Spoken alerts via Kokoro TTS (browser and CLI)
- **Schwab Integration**: Real-time 0DTE SPX option pricing and live order execution
- **0DTE Simulation**: Realistic option price simulation with time decay (fallback mode)
- **Advanced Trade Management**: Multiple modes (scalper, runner, trailing, aggressive) with breakeven, trailing stops, and time decay protection
- **Daily Reports**: Win rate, P&L, profit factor statistics
- **TV Replay Compatible**: Test strategies using TradingView's replay feature

## Quick Start

### 1. Clone and Setup

```bash
cd keryx

# Create config directory if needed
mkdir -p config
```

### 2. Configure Secrets

Keryx uses **git-crypt + direnv** to securely manage secrets (API keys, passwords, tokens).

**How it works:**
- Secrets are stored in `.envrc` (a shell script that exports environment variables)
- **git-crypt** encrypts `.envrc` when committed to git (even you can't read it in git history)
- **direnv** automatically loads `.envrc` when you `cd` into the project directory
- Docker Compose reads the environment variables from your shell

**One-time setup:**

```bash
# 1. Install tools
brew install git-crypt gnupg direnv

# 2. Initialize git-crypt (already done in this repo)
# git-crypt init  # Skip this - already configured

# 3. Unlock the encrypted files with your key
git-crypt unlock ~/keryx-git-crypt.key
# (If you don't have the key, ask the repo owner)

# 4. Set up direnv in your shell
echo 'eval "$(direnv hook zsh)"' >> ~/.zshrc
source ~/.zshrc

# 5. Allow direnv to load .envrc in this directory
cd /path/to/keryx
direnv allow
```

**Creating .envrc (first time or new machine):**

```bash
# Copy the template
cp .envrc.template .envrc

# Edit with your actual credentials
nano .envrc

# Required variables:
# - THETADATA_USERNAME, THETADATA_PASSWORD (for historical options data)
# - SCHWAB_CLIENT_ID, SCHWAB_CLIENT_SECRET, SCHWAB_CALLBACK_URL (for live trading)
# - CLOUDFLARE_TUNNEL_TOKEN (for webhooks)

# Allow direnv to load it
direnv allow

# Verify it worked
echo $THETADATA_USERNAME  # Should show your email
```

**Daily use:**
- Just `cd` into the project directory - direnv auto-loads secrets
- No need to manually export variables or source files
- Secrets never touch the git repository in plaintext

**Security notes:**
- `.envrc` is encrypted in git commits (git-crypt does this automatically)
- Even if someone reads the file from git, they see encrypted gibberish
- Your encryption key (`~/keryx-git-crypt.key`) should be backed up securely
- Never commit the key to the repository

### 3. Configure Trading

Edit `config/trading.yml`:

```yaml
trading:
  enabled: true
  min_confidence: 75        # Minimum confidence to open trade
  profit_target_pct: 50.0   # Exit at 50% gain
  stop_loss_pct: 30.0       # Exit at 30% loss
  max_open_trades: 1
```

### 4. Start Services

```bash
# Start PostgreSQL and Keryx
docker-compose up -d

# View logs
docker-compose logs -f tts-service
```

### 5. Configure TradingView Alerts

Set webhook URL in TradingView: `http://YOUR_IP:8000/webhook/alert`

**Port Configuration:**
- Port 8000: FastAPI HTTP server (webhooks, API endpoints)
- Port 8001: WebSocket server (audio + real-time updates)

**Signal Alert Example (from PB Reversals):**
```
MES1! 5m Bullish pin bar at {{close}}, confidence 75
```

**Data Alert Example (from KDLI):**
```
STATIC|{{ticker}}|sett:{{plot_0}}|ph:{{plot_1}}|pl:{{plot_2}}
```

## Web Dashboard

Keryx includes a React-based web dashboard that provides real-time monitoring, trade management, and analytics. The dashboard connects via WebSocket for live updates and audio alerts.

### Features

**Dashboard Tab:**
- Live positions grid with real-time P&L updates
- Quick stats: Open positions count, Total P&L, Breakeven count
- SPX price ticker
- WebSocket connection status indicator
- Individual position cards with:
  - Entry/current/strike prices
  - P&L percentage and dollar amounts
  - Peak P&L and max drawdown tracking
  - Confidence score display
  - Management mode selector (scalper/runner/trailing/aggressive)
  - Close position button
- Close All button (appears when positions are open)

**Alerts Tab:**
- Real-time alert stream from TradingView
- Filter by type: All, Signals Only, Levels, Zones, Price Updates
- Color-coded confidence scores
- Alert metadata: timestamp, source, direction

**Report Tab:**
- Daily performance statistics
- Win rate, total P&L, profit factor
- Average winner/loser percentages
- Largest winner/loser tracking
- Trigger EOD button for end-of-day close

**Audio Alerts:**
- TTS alerts play directly in browser
- Requires one-time "Enable Audio" click (browser autoplay policy)
- Audio status indicator in header

### Development Mode

```bash
# Terminal 1: Start backend services (if not already running)
cd /path/to/keryx
docker-compose up -d

# Terminal 2: Start React dev server
cd apps/web-ui
npm install
npm run dev
```

The dashboard will be available at `http://localhost:5173` with hot reload enabled. The Vite dev server proxies API requests to `http://localhost:8000` and connects to WebSocket on port 8001.

### Production Build

```bash
cd apps/web-ui
npm run build
```

Build output goes to `apps/web-ui/dist/` (228-276kb bundle, 73-84kb gzipped).

### Production Deployment (Docker)

The FastAPI service can serve the React build directly in production:

1. **Add StaticFiles mount to `main.py`:**
```python
from fastapi.staticfiles import StaticFiles

# Mount React build (after all API routes)
app.mount("/", StaticFiles(directory="/app/web-ui/dist", html=True), name="ui")
```

2. **Update `docker-compose.yml`:**
```yaml
tts-service:
  volumes:
    - ./apps/tts-service:/app
    - ./apps/web-ui/dist:/app/web-ui/dist  # Mount React build
```

3. **Rebuild and deploy:**
```bash
cd apps/web-ui
npm run build

cd ../..
docker-compose restart tts-service
```

Dashboard will be available at your Keryx base URL (e.g., `https://keryx.io/`). The `/webhook/alerts` endpoint remains unchanged for TradingView.

### Usage Tips

**Audio Alerts:**
- Click "Enable Audio" in the header before expecting TTS playback
- Required due to browser autoplay policies
- Green indicator shows audio is enabled and playing

**WebSocket Connection:**
- Green dot = connected, red dot = disconnected
- Dashboard auto-reconnects with exponential backoff
- Real-time position P&L updates require active WebSocket

**Management Modes:**
- Change trade mode on-the-fly using the dropdown on each position card
- Modes: scalper, runner, trailing, aggressive
- Changes take effect immediately
- See [Trade Management](#trade-management) section for mode details

**Close All Trades:**
- Close All button only appears when positions are open
- Confirmation via toast notification
- Useful for emergency exits or EOD cleanup

**Alert Filtering:**
- Use dropdown to focus on specific alert types
- "Signals Only" shows actionable trade alerts
- Levels/Zones show qualification data from KDLI/FVG

**Keyboard Shortcuts:**
- `Cmd/Ctrl + R` - Refresh current view
- Use browser's built-in navigation (tab, arrow keys, enter)

### Troubleshooting

**WebSocket won't connect:**
- Verify backend is running: `docker-compose ps`
- Check CORS configuration in `main.py` includes your origin
- Development: Ensure `allow_origins=["http://localhost:5173"]`

**Audio not playing:**
- Click "Enable Audio" button in header (required on first visit)
- Check browser console for audio decoding errors
- Verify TTS service is generating audio (check backend logs)

**API requests failing:**
- Development: Vite proxy should forward `/api/*` to `http://localhost:8000`
- Production: Verify StaticFiles mount comes after all API routes
- Check browser network tab for CORS or 404 errors

**Build errors:**
- Clear cache: `rm -rf node_modules dist && npm install`
- Verify Node.js version >= 18
- Check for TypeScript errors: `npm run type-check`

## Alert Formats

### Signal Alerts (Plain Text)
Human-readable alerts that trigger TTS and potentially open trades:
```
MES1! 5m Bullish pin bar at 6045, confidence 75
MES1! approaching Settlement
MES1! broke above Prior RTH High by 5 points
```

### Data Alerts (Pipe-Delimited)
Machine-readable alerts for level tracking (no TTS):
```
STATIC|MES1!|sett:6050|ph:6075|pl:5980
DYNAMIC|MES1!|price:6045|vwap:6048|dhb:6042
FVG|MES1!|bull|6050|6045
```

## API Endpoints

### Core Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/webhook/alert` | POST | Receive TradingView alerts |
| `/status` | GET | Service status and available modes |
| `/options/status` | GET | Schwab client status and underlying price |
| `/ws` | WebSocket | Real-time updates (audio + JSON) |

### Trading Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/positions` | GET | Current open positions |
| `/positions/pnl` | GET | Aggregated P&L stats |
| `/trades` | GET | All trades (open and closed) |
| `/trades/{id}/close` | POST | Close specific trade |
| `/trades/close-all` | POST | Close all open trades |
| `/trades/{id}/mode` | PATCH | Change trade management mode |
| `/trades/from-alert/{alert_id}` | POST | Open trade from alert |

### Data Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/alerts` | GET | Alert history (params: `limit`, `offset`, `alert_type`) |
| `/report` | GET | Daily report (param: `date=YYYY-MM-DD`) |
| `/eod` | POST | Trigger end-of-day close and report |

## Schwab API Integration

Keryx uses the **Schwab REST API** (via [schwab-py](https://github.com/alexgolec/schwab-py)) for live option pricing and order execution.

### Pricing Modes

**Live Pricing** (when Schwab client configured):
- Real-time 0DTE SPX option quotes via REST API
- ATM option selection by delta (~0.50)
- Fallback to simulator if API unavailable

**Simulated Pricing** (fallback):
- Realistic time decay model
- ~0.50 delta ATM, varies with moneyness
- Square root time decay, accelerates toward expiry

### Trading Modes

Configure in `config/trading.yml`:

```yaml
trading:
  enabled: true           # Enable trade tracking
  live_trading: false     # false = simulation, true = real orders
```

**Simulation Mode** (`live_trading: false`, default):
- Uses real Schwab prices (if available)
- Records trades in database only
- No real orders placed
- Safe for testing and strategy validation

**Live Trading Mode** (`live_trading: true`):
- Places real market orders via Schwab API
- Tracks order IDs and fills
- Requires Schwab account with trading permissions
- **Start with paper trading account!**

### Setup Schwab API

See [SCHWAB_SETUP.md](SCHWAB_SETUP.md) for detailed instructions:

1. Register app at https://developer.schwab.com
2. Configure credentials in `.env`
3. Authenticate via OAuth
4. Tokens auto-refresh

### Verify Integration

```bash
# Check Schwab client status
curl http://localhost:8000/options/status

# Should show:
# {
#   "client": "schwab_rest",
#   "live_trading": false,
#   "underlying_price": 6050.25
# }
```

## Option Price Simulation

When Schwab API is unavailable, the simulator models key 0DTE dynamics:

- **Time Decay**: Square root decay, accelerates toward expiry
- **Delta**: ~0.50 ATM, varies with moneyness
- **Extrinsic Value**: Peaks ATM, collapses toward expiry

```python
# Example: Morning entry vs noon entry for same +5 point move

# 7:00 AM entry, exit at 7:30 (+5 pts)
Entry: $3.80, Exit: $5.60, P&L: +47%

# 11:00 AM entry, exit at 11:30 (+5 pts)
Entry: $2.20, Exit: $5.15, P&L: +134% (less time value to lose)
```

## Trading Logic

```
Signal arrives
    │
    ▼
confidence >= threshold?
    │
   YES
    │
    ▼
max trades reached?
    │
   NO
    │
    ▼
OPEN TRADE
    │
    ├── Price updates arrive
    │       │
    │       ▼
    │   Check stop/target
    │       │
    │       ├── Hit target → CLOSE (win)
    │       ├── Hit stop → CLOSE (loss)
    │       └── EOD → CLOSE
    │
    ▼
Record outcome
```

## Ticker Mapping & Level Correlation

Keryx intelligently maps signal tickers to the appropriate ticker for level lookups, ensuring accurate qualification regardless of which instrument generates the signal.

### How Ticker Mapping Works

When a signal arrives (e.g., SPX reversal from PBR indicator), the signal qualifier automatically maps it to the correct ticker for level/zone lookups:

```python
def map_ticker_for_levels(signal_ticker: str) -> str:
    """
    Map signal ticker to the ticker used for levels/zones.

    SPX uses MES1 levels (volume-based analysis on futures)
    """
    ticker_map = {
        "SPX": "MES1",     # SPX options use MES levels
        "MES1": "MES1",    # MES uses own levels
        "MNQ1": "MNQ1",    # MNQ uses own levels
        "ES": "MES1",      # ES maps to MES
        "NQ": "MNQ1",      # NQ maps to MNQ
    }
    return ticker_map.get(signal_ticker, signal_ticker)
```

### Why SPX Uses MES Levels

**Volume Profile:** ES/MES futures have significantly higher volume than SPX cash index. Levels derived from futures volume profile (VWAP, POC, VAH/VAL) are more reliable and meaningful.

**High Correlation:** SPX and ES/MES move in near-perfect lockstep (correlation ~1.0), making MES levels directly applicable to SPX trading.

**Consistent Data Source:** All key levels (VWAP, Market Profile, settlement, etc.) come from the same instrument, ensuring consistency in qualification logic.

### Practical Example

**Your Setup:**
- PBR indicator on SPX 5m chart generates reversal signals
- KDLI/MPL indicators on MES1 chart track levels (VWAP, POC, settlement)
- Signal qualifier receives: `"SPX reversal at 6050, confidence 75"`

**What Happens:**
1. Signal ticker = `SPX`
2. Qualifier maps: `SPX → MES1`
3. Looks up MES1 levels from database (VWAP: 6048, POC: 6045, etc.)
4. Adjusts confidence based on proximity to MES1 levels
5. Opens SPX option trade using qualified confidence

**Result:** SPX signals are qualified using MES volume-based levels, combining the best of both instruments.

### Supported Mappings

| Signal Ticker | Levels Ticker | Use Case |
|---------------|---------------|----------|
| SPX | MES1 | SPX option trading with MES levels |
| MES1 | MES1 | Direct MES futures trading |
| MNQ1 | MNQ1 | Direct MNQ futures trading |
| ES | MES1 | Legacy ES signals |
| NQ | MNQ1 | Legacy NQ signals |

### When To Use Which Ticker

**For Signal Generation (PBR, reversals):**
- Use **SPX** if trading SPX options
- Use **MES1** if trading MES futures

**For Level Tracking (KDLI, MPL, VWAP):**
- Always use **MES1** or **MNQ1** (requires volume data)
- Levels will automatically apply to SPX signals via mapping

**Bottom Line:** You can safely run PBR on SPX while all your levels come from MES/MNQ. The system handles the mapping automatically.

## Database Schema

Key tables:
- **alerts**: All received TradingView alerts (signal and data)
- **trades**: Trade records with entry/exit prices, P&L, management mode, and order IDs
- **levels**: Static and dynamic price levels (settlement, VWAP, POC, etc.)
- **zones**: Fair value gaps and supply/demand zones
- **daily_reports**: End-of-day performance summaries

See `apps/postgres/init.sql` for complete schema definitions.

## Testing with TV Replay

1. Enable trading in config
2. Start Keryx
3. Open TradingView chart with indicators
4. Enable replay mode
5. Play through the day
6. Check `/report` endpoint for results

**Iterate on configuration:**
- Adjust `min_confidence` (70, 75, 80)
- Adjust `profit_target_pct` (40%, 50%, 60%)
- Adjust `stop_loss_pct` (20%, 30%, 40%)

## Adding Indicators

### KDLI Data Alerts

Add to your KDLI Pine Script:

```pine
// Send static levels once at RTH open
var bool staticSent = false
if is_rth and bar_index == rth.bar_index_start + 1 and not staticSent
    staticSent := true
    msg = "STATIC|" + syminfo.ticker
    msg += "|sett:" + str.tostring((rth[1]).settlement)
    msg += "|ph:" + str.tostring((rth[1]).high_final)
    msg += "|pl:" + str.tostring((rth[1]).low_final)
    alert(msg, alert.freq_once_per_bar)

// Send dynamic levels every minute
var int lastDynamicBar = 0
if barstate.isconfirmed and bar_index - lastDynamicBar >= 1
    lastDynamicBar := bar_index
    msg = "DYNAMIC|" + syminfo.ticker
    msg += "|price:" + str.tostring(close)
    msg += "|vwap:" + str.tostring(ta.vwap)
    msg += "|dhb:" + str.tostring(rth.hb_curr)
    alert(msg, alert.freq_once_per_bar)

// Reset on new session
if new_rth
    staticSent := false
```

### PB Reversals Signal Alerts

Ensure your reversal alerts include:
- Ticker
- Direction (Bullish/Bearish)
- Price
- Confidence score

```pine
if bullishSignal
    confidence = calculateConfidence()  // Your confidence logic
    msg = syminfo.ticker + " " + timeframe.period + " Bullish pin bar at " 
    msg += str.tostring(close) + ", confidence " + str.tostring(confidence)
    alert(msg, alert.freq_once_per_bar)
```

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `DATABASE_URL` | `postgresql://keryx:keryx_dev@postgres:5432/keryx` | PostgreSQL connection |
| `TZ` | `America/Los_Angeles` | Timezone for market hours |

For connecting from your local machine: `postgresql://keryx:keryx_dev@localhost:5440/keryx`

For Schwab API credentials, see [SCHWAB_SETUP.md](SCHWAB_SETUP.md).

## Troubleshooting

**No trades opening:**
- Check `trading.enabled: true` in config
- Verify confidence >= min_confidence
- Check market hours (6:30 AM - 1:00 PM PT)
- Check max_open_trades not reached

**Database connection errors:**
- Ensure PostgreSQL is running: `docker-compose ps`
- Check DATABASE_URL environment variable
- Verify schema is initialized

**TTS not working:**
- Kokoro TTS is optional
- Check if `KOKORO_AVAILABLE` is True in logs
- Verify Kokoro installation

## TradingView Alert Configuration

Keryx receives price levels and signals from TradingView via webhook alerts. Alerts are categorized as **STATIC** (sent once per session) or **DYNAMIC** (updated periodically throughout the session).

## Alert Prefixes

| Prefix | Name | Type | Description |
|--------|------|------|-------------|
| `PRICE` | Price Update | DYNAMIC | 1m bar closing price for trade management |
| `PBR` | PB Reversals | SIGNAL | Reversal patterns with confidence scores |
| `KDL` | Key Daily Levels | STATIC | Prior day OHLC, overnight H/L, settlement, halfbacks |
| `MPL` | Market Profile Levels | STATIC | VAH, VAL, POC, VPOCs, single prints |
| `FVG` | Fair Value Gaps | DYNAMIC | Bull/bear FVG zones as they form |
| `MA` | Moving Averages | DYNAMIC | EMAs and SMAs at various timeframes |
| `RVW` | Rolling VWAP | DYNAMIC | Daily, weekly, monthly, quarterly, yearly VWAPs |
| `DVW` | Daily VWAP | DYNAMIC | 1-3 day anchored VWAPs |

## Alert Setup

| Indicator | Symbol | Timeframe | Condition |
|-----------|--------|-----------|-----------|
| PBR | SPX | 5m | Any alert() function call |
| KDL | MES, MNQ | 5m | Any alert() function call |
| MPL | MES, MNQ | 5m | Any alert() function call |
| FVG | MES, MNQ | 5m | Any alert() function call |
| MA | MES, MNQ | 5m | Any alert() function call |
| RVW | MES, MNQ | 5m | Any alert() function call |
| DVW | MES, MNQ | 5m | Any alert() function call |

**Total: 13 alerts** (1 SPX + 6 indicators × 2 symbols)

### Ticker Selection Notes

- **SPX**: Use for indicators that don't require volume data (e.g., KDL which only uses OHLC prices)
- **MES1!**: Use for indicators requiring volume data (VWAP, Market Profile) or where you want the micro futures price

### Message Formats

#### Static Alerts (sent once at session open)
```
KDL|MES1!|PrevHigh|6050.25
KDL|MES1!|PrevLow|6020.50
KDL|MES1!|ONHigh|6045.00
MPL|MES1!|VAH|6055.25
MPL|MES1!|POC|6040.00
```

#### Dynamic Alerts (sent every 5 minutes)
```
MA|MES1!|5m8EMA|6048.75
MA|MES1!|D21EMA|6100.50
RVW|MES1!|D|6045.25
RVW|MES1!|W|6030.00
RVW|MES1!|M|5980.50
DVW|MES1!|2D|6042.75
FVG|MES1!|bull|6050.25|6045.00
```

### Creating Alerts in TradingView

1. Open chart with correct ticker and timeframe (see table above)
2. Add the indicator to the chart
3. Right-click on chart → "Add Alert"
4. **Condition**: Select the indicator, then "Any alert() function call"
5. **Trigger**: "Once Per Bar Close"
6. **Expiration**: Set to "Open-ended" or your preferred duration
7. **Alert actions**:
   - Enable "Webhook URL"
   - Enter your Keryx webhook endpoint: `http://localhost:8000/webhook/alert`
8. **Alert name**: Use indicator name for easy identification (e.g., "Keryx - MA")

### Alert Frequency

| Alert Type | Approx. Messages/Day | Notes |
|------------|---------------------|-------|
| KDL | 10-15 | Once at 6:30 AM PT |
| MPL | 5-10 | Once at 6:30 AM PT |
| FVG | Variable | Only when new gaps form |
| MA | ~800 | ~10 MAs × 78 bars (6.5 hrs RTH) |
| RVW | ~400-600 | ~5-8 VWAPs × 78 bars |
| DVW | ~80-240 | 1-3 VWAPs × 78 bars |

### Recommended Alert Priority

For TTS announcements, consider these priority levels:

| Priority | Alert Types | Rationale |
|----------|-------------|-----------|
| High | FVG, KDL, MPL | Actionable trade zones |
| Medium | DVW (2D), RVW (D/W) | Key intraday reference levels |
| Low | MA, RVW (M/Q/Y) | Background context, less frequent announcements |

## Download the Kokoro Models
```
# From the root
wget https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx
wget https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin
```

## Development Workflow

The server is set up for hot reload. The docker-compose has:
```
volumes:
  - ./apps/tts-service:/app   # Mounts local files into container
command: uvicorn main:app --host 0.0.0.0 --port 8000 --reload
```
So when you edit files in apps/tts-service/, uvicorn detects Python code changes and restarts automatically. You only need to rebuild when:

* Changing requirements.txt (new dependencies)
* Changing Dockerfile
* Changing anything in apps/postgres/

For those: `docker-compose build --no-cache tts-service && docker-compose up -d`

* config/*.yml files

For those: `docker-compose restart tts-service`

## Trade Management

Keryx supports flexible trade management through configurable **modes** — predefined combinations of rules that control how trades are monitored and closed.

### Management Modes

Each trade is assigned a management mode when opened. The mode determines which exit rules are active.

| Mode | Description | Best For |
|------|-------------|----------|
| `scalper` | Fixed target/stop, no trailing | Quick in-and-out trades |
| `runner` | No fixed target, breakeven protection | Letting winners run |
| `trailing` | Trail profits, lock in gains | Trending moves |
| `aggressive` | Tight stops, trail everything | High-conviction setups |

### Exit Rules

#### Fixed Target
Closes trade when profit reaches a fixed percentage.
```yaml
profit_target_pct: 50  # Exit at 50% profit
# Set to null to disable fixed target
```

#### Stop Loss
Closes trade when loss reaches a fixed percentage.
```yaml
stop_loss_pct: 30  # Exit at 30% loss
```

#### Breakeven
After reaching a profit threshold, moves stop to lock in a small profit.
```yaml
breakeven:
  enabled: true
  trigger_pct: 25   # Activate after 25% profit
  lock_pct: 5       # Lock in 5% profit (stop moves to +5%)
```

#### Trailing Stop
After reaching a profit threshold, trails stop behind the peak profit.
```yaml
trailing:
  enabled: true
  trigger_pct: 30   # Start trailing after 30% profit
  trail_pct: 15     # Always trail 15% behind peak
```

**Example:** Trade hits 50% profit (new peak), trailing stop is at 35%. If price retraces to 35% profit, trade closes.

#### Time Decay Guard
Tightens stop as end-of-day approaches, protecting against theta decay in 0DTE options.
```yaml
time_decay:
  enabled: true
  start_minutes: 30    # Start tightening 30 min before close
  final_stop_pct: 10   # Tighten stop to 10% at close
```

**Example:** With 30 min start and 10% final stop:
- 30 min to close: stop at normal level (e.g., -30%)
- 15 min to close: stop at -20% (halfway)
- 0 min to close: stop at -10%

### Rule Priority

When multiple rules are active, the **tightest stop wins**:

1. Trailing stop (if triggered and above other stops)
2. Time decay stop (if within window)
3. Breakeven stop (if triggered)
4. Fixed stop loss (default)

### Entry Restrictions

| Setting | Description |
|---------|-------------|
| `last_entry_time` | No new trades after this time (e.g., "12:30") |
| `eod_close_time` | Close all positions by this time (e.g., "12:59") |

### Configuration Example
```yaml
trading:
  default_mode: "runner"
  last_entry_time: "12:30"
  
  modes:
    runner:
      profit_target_pct: null      # No fixed target
      stop_loss_pct: 30
      breakeven:
        enabled: true
        trigger_pct: 25
        lock_pct: 5
      trailing:
        enabled: false
      time_decay:
        enabled: true
        start_minutes: 30
        final_stop_pct: 10
```

### API Endpoints

#### Change Trade Mode
Change the management mode of an open trade.
```bash
curl -X PATCH http://localhost:8000/trades/{trade_id}/mode \
  -H "Content-Type: application/json" \
  -d '{"mode": "trailing"}'
```

**Response:**
```json
{
  "status": "ok",
  "trade_id": "abc-123",
  "previous_mode": "runner",
  "new_mode": "trailing"
}
```

#### Get Available Modes
```bash
curl http://localhost:8000/status
```

Returns `available_modes` in the response.

### Exit Reasons

Trades can close with the following `exit_reason` values:

| Reason | Description |
|--------|-------------|
| `target` | Fixed profit target hit |
| `stop_loss` | Fixed stop loss hit |
| `breakeven` | Breakeven stop hit (after trigger) |
| `trailing_stop` | Trailing stop hit |
| `time_decay` | Time decay guard stop hit |
| `direction_change` | Opposite direction signal received |
| `eod_risk` | EOD risk management (not sufficiently ITM) |
| `settlement` | Market close / 0DTE expiry |
| `manual` | Manually closed via API |

## Backtesting

Keryx includes a powerful backtesting engine that allows you to validate TradingView signals against historical options pricing data. The backtest engine uses the same shared modules (`pnl_calculator.py`, `exit_checker.py`, `signal_qualifier.py`) as live trading, ensuring consistent behavior between simulation and production.

### How It Works

The backtesting process:

1. **Gather signals**: Collects all TradingView signals that occurred during the selected date range
2. **Apply qualification**: Runs signals through the Signal Qualifier (or uses raw confidence if toggled)
3. **Simulate trades**: Opens trades based on qualified signals and selected management modes
4. **Calculate P&L**: Uses historical options pricing data to determine entry/exit prices and profits
5. **Generate reports**: Provides detailed statistics, trade logs, and tag analysis

### What Backtesting Validates

✅ **Signal quality**: Whether TradingView reversal signals have predictive edge
✅ **Trade management**: Which mode (runner, trailing, aggressive, scalper) performs best
✅ **Win rate and risk/reward**: Realistic expectation of success rates
✅ **Optimal settings**: Best confidence thresholds, profit targets, stop losses
✅ **Time-of-day patterns**: When signals work best during the trading session
✅ **Tag performance**: Which signal characteristics correlate with winning trades

### Understanding Backtest vs Live Performance

Live trading results will differ from backtest results. It's important to understand which factors are **systematic costs** (always against you) versus which can be **neutral over time**.

#### Systematic Costs (Always Against You)

These costs are unavoidable and always reduce your returns:

##### 1. Bid-Ask Spread (ALWAYS A COST)

**The Issue**: Historical pricing data typically shows mid-prices or last traded prices, not the actual bid-ask spread you'll encounter when trading.

**Why It's Systematic**:
- You ALWAYS buy options at the **ASK** (higher price)
- You ALWAYS sell options at the **BID** (lower price)
- This costs you on EVERY trade, with no offsetting benefit

**Example**: For a $5.00 option with a $0.30 spread:
- Backtest assumes: Buy at $5.00, sell at $5.00 = breakeven
- Reality: Buy at $5.15 (ask), sell at $4.85 (bid) = -6% loss

**SPX Reality**: SPX options are highly liquid. Typical spreads:
- ATM options: $0.10-0.30 (2-6% on a $5 option)
- OTM options: $0.20-0.50 (4-10% on a $5 option)

**Impact**: 2-6% systematic drag per trade

##### 2. Commission and Fees (ALWAYS A COST)

**Costs Per Trade**:
- Broker commission: $0.50-0.65 per contract per side = $1.00-1.30 round trip
- Index options fee: ~$0.10-0.25 per contract
- Exchange fees: ~$0.05-0.15 per contract
- **Total**: $1.20-1.70 per contract round trip

**Impact**: On a $500 option trade, $1.50 in fees = 0.3% (not huge, but adds up)

**Impact**: 0.3-0.5% systematic drag per trade

#### Potentially Neutral Factors

These factors can work both for and against you, potentially averaging out over time:

##### 3. Slippage (CAN BE NEUTRAL WITH LIMIT ORDERS)

**The Issue**: Backtests assume instant fills at exact prices. Real markets don't work that way.

**IMPORTANT DISTINCTION - Order Type Matters**:

**Limit Orders (Can Be Neutral)**:
- ✅ **Favorable**: Place limit buy at $5.00, price dips to $4.95, you get filled at $4.95 (better!)
- ❌ **Unfavorable**: Place limit buy at $5.00, price jumps to $5.10 before fill, you miss the trade
- 🔄 **Over time**: These can roughly cancel out if you use limit orders strategically
- **Net effect**: ~0% (neutral)

**Market Orders (Always Negative)**:
- You buy at ask, sell at bid, and during volatility you get worse fills
- **Net effect**: -1-2% per trade

**Stop Loss Orders (Usually Negative)**:
- Stop triggers at -30%, executes as market order, fills at -32% during volatile move
- Rarely fills better than your stop price
- **Net effect**: -0.5-1.5% per trade

**Strategy Impact**:
- If you use **limit orders** for entries and normal exits: Slippage can be neutral
- If you use **market orders**: Expect negative slippage
- **Stop losses**: Almost always slight negative slippage (unavoidable for risk management)

##### 4. Signal Timing (CAN BE NEUTRAL)

**The Issue**: Execution delay between signal generation and order placement.

**Can Work Both Ways**:
- ✅ **Favorable**: Price moves in your favor during delay, you get better entry
- ❌ **Unfavorable**: Price moves against you during delay, you get worse entry
- 🔄 **Over time**: If delay is consistent and random relative to price direction, averages to neutral

**Net effect**: ~0% (neutral if delay is random)

**CRITICAL EXCEPTION - Signal Repainting**:

If your indicator repaints historical signals, this is NOT neutral - it's systematically optimistic.

**Repainting Risk**: Some Pine Script indicators look perfect historically but change their signals after the fact. This makes backtests unrealistically optimistic.

**Verification**:
```pine
// Ensure your indicator uses confirmed bars
if barstate.isconfirmed
    // Only generate signals on confirmed candles
```

**Mitigation**:
- Verify indicator doesn't repaint using TradingView's replay feature
- Test on out-of-sample data (dates not used during indicator development)
- If uncertain, assume 1-candle delay systematically (slight negative)

##### 5. Fill Certainty (MOSTLY NEUTRAL)

**The Issue**: Backtests assume 100% fill rate at your desired price.

**Can Work Both Ways**:
- ✅ **Favorable**: Miss a trade that would have been a loser
- ❌ **Unfavorable**: Miss a trade that would have been a winner
- 🔄 **Over time**: Could average out if fill misses are random

**Reality**: You're more likely to miss fills during volatile moves, which could be when big winners run or when stops save you. Likely slight net negative.

**Net effect**: -0.5-1% (slightly negative)

#### Data Quality Considerations

##### 6. Historical Data Accuracy

**The Issue**: Historical options data can have gaps, stale quotes, or inaccuracies.

**Considerations**:
- Are the historical prices accurate and complete?
- Do they represent actual tradeable prices or theoretical models?
- Are there missing data points during volatile periods?
- Is the timestamp precision sufficient (minute-level vs tick-level)?

**Using Thetadata**: Generally high-quality data, but verify:
- Check for gaps in the data
- Compare prices to known reference points
- Validate that bid-ask spreads look reasonable

**Impact**: Variable, but good data sources minimize this issue

### Realistic Expectations

Live trading performance depends heavily on **order type strategy**:

#### Best Case: Smart Limit Order Usage

**Strategy**: Use limit orders for entries and profit-taking exits. Only use market orders for stop losses (risk management).

**Systematic costs**:
- Bid-ask spread: 2-6% per trade
- Commission/fees: 0.3-0.5% per trade
- **Total systematic drag**: 2.5-6.5% per trade

**Potentially neutral factors**:
- Limit order slippage: ~0% (averages out)
- Signal timing: ~0% (if random delay)
- Fill certainty: -0.5% (slight negative)
- Stop loss slippage: -1% (only on stopped trades)

**Net effect**: **5-10% worse than backtest**

**Example**:
- Backtest shows: +$500/day average
- Realistic live expectation: +$450-475/day (very achievable with limit orders!)

#### Realistic Case: Mixed Order Types

**Strategy**: Mix of limit entries, some market orders, market stop losses.

**Systematic costs**: 2.5-6.5% per trade
**Additional slippage**: -1-2% (some market orders)
**Net effect**: **10-15% worse than backtest**

**Example**:
- Backtest shows: +$500/day average
- Realistic live expectation: +$425-450/day

#### Worst Case: All Market Orders

**Strategy**: Market orders for everything (not recommended).

**Systematic costs**: 2.5-6.5% per trade
**Market order slippage**: -2-3% per trade (all orders at worse prices)
**Net effect**: **15-20% worse than backtest**

**Example**:
- Backtest shows: +$500/day average
- Realistic live expectation: +$400-425/day

#### Key Takeaway

**The gap between backtest and live results is largely within your control** based on order execution strategy:
- ✅ **Best**: Aggressive limit order usage = ~5-10% gap
- ⚠️ **Okay**: Mixed approach = ~10-15% gap
- ❌ **Suboptimal**: All market orders = ~15-20% gap

**SPX Advantages**:
- SPX options are VERY liquid (tight spreads, better fills)
- 1-contract size has minimal market impact
- Limit orders fill reliably at reasonable prices

### Making Backtests More Realistic

To improve backtest accuracy, account for systematic costs and your expected order execution strategy:

#### Conservative Adjustment (Limit Order Strategy)

```python
# Systematic costs only (best case scenario)
spread_cost_pct = 3.5      # Average bid-ask spread cost
commission_pct = 0.4        # Commission and fees

# Only apply stop loss slippage (limit orders don't have systematic slippage)
stop_slippage_pct = 1.0     # Only on stopped-out trades

# Adjusted P&L calculation
raw_pnl = (exit_price - entry_price) / entry_price * 100

# Deduct systematic costs
adjusted_pnl = raw_pnl - spread_cost_pct - commission_pct

# If trade hit stop loss, apply stop slippage
if exit_reason == "stop_loss":
    adjusted_pnl -= stop_slippage_pct

# Result: Backtest P&L reduced by ~4% on wins, ~5% on losses
```

#### Pessimistic Adjustment (Market Order Strategy)

```python
# Systematic costs
spread_cost_pct = 3.5
commission_pct = 0.4

# Market order slippage (applies to all trades)
entry_slippage_pct = 1.0    # Worse entry on all trades
exit_slippage_pct = 1.5     # Worse exit on all trades

# Adjusted P&L calculation
raw_pnl = (exit_price - entry_price) / entry_price * 100

# Deduct all costs
adjusted_pnl = raw_pnl - spread_cost_pct - commission_pct - entry_slippage_pct - exit_slippage_pct

# Result: Backtest P&L reduced by ~6.5% per trade
```

#### Recommended Approach

**Start with conservative adjustment** (assume limit orders work). Then:
1. Run historical backtest with conservative adjustments
2. If results still show strong edge, proceed to live trading
3. Start with 1 contract to validate real-world vs adjusted backtest
4. Track actual slippage and fills over 20-30 trades
5. Refine your adjustment factors based on reality

### Backtesting Best Practices

1. **Verify signal repainting**: Use TradingView replay mode to confirm signals don't change after the fact (CRITICAL!)
2. **Account for systematic costs**:
   - Bid-ask spreads: 3-4% per trade (always a cost)
   - Commissions: 0.3-0.5% per trade (always a cost)
3. **Choose your execution strategy**:
   - Plan to use limit orders? Assume minimal additional slippage (~4% total drag)
   - Plan to use market orders? Assume 6-7% total drag
4. **Adjust backtest P&L**: Deduct systematic costs from all trades before evaluating edge
5. **Use out-of-sample data**: Don't backtest on the same dates used to develop your indicator
6. **Test multiple periods**: Include volatile and calm market conditions
7. **Verify data quality**: Check for gaps, stale quotes, or suspicious prices in historical data
8. **Start small live**: Begin with 1 contract to validate real-world vs adjusted backtest
9. **Track reality vs backtest**:
   - Record actual fills vs intended prices
   - Measure real slippage over 20-30 trades
   - Refine your adjustment factors
10. **Conservative position sizing**: Size positions based on adjusted (conservative) backtest results
11. **Plan for limit orders**: If backtesting shows edge after adjustments, commit to disciplined limit order usage in live trading

### Historical Data Requirements

For comprehensive backtesting, you'll need:

**1. Historical Options Pricing**:
- Source: [Thetadata](https://thetadata.net) (~$50/month, best option)
- Data: SPX 0DTE option chains with bid/ask/last for each strike
- Timeframe: At least 30 days, ideally 3-6 months
- Resolution: Minute-level bars minimum

**2. Historical Underlying Prices**:
- Source: Included with Thetadata or free from most providers
- Data: SPX index price (minute bars)
- Purpose: Delta calculation and strike selection

**3. Historical TradingView Signals**:
- Source: Export from Pine Script indicator logs
- Format: CSV with timestamp, direction, price, confidence
- **Critical**: Verify signals don't repaint

**Greeks**: Delta is actively used for strike selection in Keryx. Other Greeks (gamma, theta, vega) are stored but not used for backtesting. If using fixed strikes from TradingView signals, you likely don't need Greeks.

### Getting Started with Historical Backtesting

**Step 1: Acquire historical data**
```bash
# Sign up for Thetadata (~$50/month)
# Download SPX options data for desired date range
# Export to CSV or use their API
```

**Step 2: Export TradingView signals**
```pine
// In your Pine Script indicator
// Add logging for historical signal export
if bullishSignal
    log.info(str.tostring(time) + "," + "BULL" + "," + str.tostring(close) + "," + str.tostring(confidence))
```

**Step 3: Ingest data into Keryx**
```bash
# Create ingestion script (future enhancement)
python scripts/ingest_historical_data.py --start 2024-12-01 --end 2024-12-31
```

**Step 4: Run backtests**
- Use the Backtest UI in the web dashboard
- Select date range
- Choose trading modes to compare
- Adjust qualification settings
- Review results and tag analysis

**Step 5: Validate live**
- Start with 1 contract
- Compare live P&L to backtest expectations
- Adjust position sizing based on actual results

### What Makes Keryx's Backtesting Valuable

Despite the limitations above, Keryx's backtesting is still **extremely valuable** because:

✅ **Same code path**: Uses identical modules as live trading (no simulation divergence)
✅ **Real options prices**: Uses actual historical Schwab/Thetadata prices, not theoretical models
✅ **Sophisticated trade management**: Tests all exit rules (breakeven, trailing, time decay)
✅ **Multi-mode comparison**: Quickly identifies which management style works best
✅ **Tag analysis**: Reveals which signal characteristics predict winning trades
✅ **SPX liquidity**: SPX options are highly liquid, minimizing real-world friction vs other underlyings

### Bottom Line

Backtesting will tell you whether your strategy has **fundamental edge**. While raw backtest numbers will be optimistic, the gap is **predictable and manageable**:

**Key Insights**:
- Only bid-ask spreads and commissions are truly systematic costs (~3-4% per trade)
- Slippage can be neutral if you use limit orders strategically
- With smart execution, live results can be ~90-95% of backtest results (not 70-80%!)
- The **relative performance** between different modes, thresholds, and settings will be accurate

**Use backtesting to**:
- Validate signal quality and identify edge
- Optimize trade management rules (which mode works best)
- Compare qualification settings and thresholds
- Set realistic profit expectations with proper cost adjustments
- Build confidence before risking capital

**Then**:
1. Adjust backtest P&L for systematic costs (3-4% per trade)
2. If edge remains after adjustment, proceed to live trading
3. Start with 1 contract and limit orders
4. Track reality vs adjusted backtest over 20-30 trades
5. Scale up as you validate the edge

**Your execution strategy matters** - commit to limit orders and the gap between backtest and reality can be surprisingly small.

## The Market Tax Framework

Understanding trading costs as "market tax" - unavoidable overhead required to participate in markets - provides clarity and focus for building profitable strategies.

### What Is Market Tax?

**Market tax** is the systematic overhead cost of executing trades, similar to rent, utilities, and taxes for traditional businesses. These costs are unavoidable but predictable.

**Your Market Tax Components**:
- Bid-ask spreads: ~3-4% per trade (always paid)
- Commissions/fees: ~0.3-0.5% per trade (always paid)
- Stop loss slippage: ~1% per trade (only on stopped trades, averaged)
- **Total market tax**: ~4-5% per trade

**Key insight**: These aren't "unfair" costs - they're the price of participating in liquid markets. Every trader pays them.

### The Profitability Equation

```
Gross Edge - Market Tax = Net Profit

Profitable trading requires:
Gross Edge > Market Tax + Desired Net Profit
```

**Example**:
```
Target net profit:     +7% per trade
Required market tax:   +4% per trade
Minimum gross edge:    +11% per trade
```

If your signals and trade management can generate >11% gross profit per trade, you'll net 7% after market tax.

### Why This Mindset Is Powerful

#### 1. Clarity of Goal

**Wrong question**: "How do I minimize slippage and avoid costs?"

**Right question**: "Is my gross edge > 5%?"

- If yes → Profitable after market tax
- If no → Need better signals or trade management

**Focus shifts** from obsessing over pennies to building real edge.

#### 2. Honest Backtesting

Deduct market tax from every trade in your backtest:

```python
# Conservative market tax adjustment
market_tax_pct = 4.0  # 3.5% spread + 0.4% commission + 0.1% buffer

# Apply to each trade
adjusted_pnl = raw_pnl - market_tax_pct

# If still profitable → you have real edge
```

**Backtest workflow**:
1. Run historical backtest with raw data
2. Deduct 4% market tax from every trade
3. Look at net results
4. If net P&L is positive and acceptable → proceed to live trading
5. Start with 1 contract to validate

**Example results**:
```
Raw backtest:    +15% avg per trade, +$800/day (50 trades)
Market tax:      -4% per trade, -$200/day
Net expected:    +11% avg per trade, +$600/day
Live results:    +$550/day (within 10% of expected)
```

The ~$50 difference is normal variance. You're in the right ballpark.

#### 3. Focus on What Matters

**High-impact activities** (hours spent → big returns):
- ✅ **Signal quality**: Better reversal detection = +5-10% gross edge per trade
- ✅ **Trade management**: Optimized exits = +3-5% gross edge per trade
- ✅ **Qualification logic**: Filter bad signals = +2-3% win rate improvement
- ✅ **Backtesting validation**: Ensure edge is real = avoid total strategy failure

**Low-impact activities** (hours spent → tiny returns):
- ❌ Shopping for cheaper broker: Save 0.1-0.2% per trade = +$1-2/day
- ❌ Optimizing limit orders: Save $0.05-0.10 per fill = +$2-5/day
- ❌ Micro-managing execution: Save 0.1% slippage = +$5/day
- ❌ Worrying about unavoidable overhead: Save $0 (impossible)

**ROI comparison**:
- 10 hours improving signal qualification → +$50-100/day (sustainable)
- 10 hours optimizing commissions → +$2-3/day (one-time)

**Conclusion**: Spend time building edge, not shaving overhead.

#### 4. Scalability Is Simple

Market tax is **percentage-based**, so it scales linearly with position size:

| Contracts | Trades/Day | Gross/Trade | Market Tax | Net/Trade | Daily Net |
|-----------|------------|-------------|------------|-----------|-----------|
| 1 | 10 | +15% | -4% | +11% | +$550 |
| 2 | 10 | +15% | -4% | +11% | +$1,100 |
| 5 | 10 | +15% | -4% | +11% | +$2,750 |
| 10 | 10 | +15% | -4% | +11% | +$5,500 |

**Key observations**:
- Market tax percentage stays constant (4%)
- Gross edge percentage stays constant (15%)
- Net profit percentage stays constant (11%)
- **Dollar profits scale perfectly with size**

**Scaling strategy**:
1. Prove edge at 1 contract (net +7-11% per trade)
2. Validate over 50-100 trades
3. Scale to 2 contracts, validate again
4. Continue scaling while maintaining edge

**Market tax doesn't increase with scale** - it's always ~4% whether you're trading 1 contract or 100.

### Comparison to Other Businesses

**Options Trading Overhead**:
```
Revenue (gross edge):        100%
- Market tax (overhead):     -4%
= Net profit:                 96%

Overhead ratio: 4%
```

**Traditional Businesses**:
```
Restaurant:
Revenue:                     100%
- Food cost:                 -30%
- Labor:                     -30%
- Rent/utilities:            -15%
- Other overhead:            -10%
= Net profit:                 15%

Overhead ratio: 85%
```

```
SaaS Startup:
Revenue:                     100%
- Engineering salaries:      -25%
- Sales/marketing:           -20%
- Hosting/infrastructure:    -10%
- Other overhead:            -15%
= Net profit:                 30%

Overhead ratio: 70%
```

**You've got one of the lowest overhead businesses possible**: Only 4% goes to "rent" (market makers providing liquidity), the rest is yours if you have edge.

### Practical Application

#### Evaluating Strategy Edge

**Step 1**: Run backtest, calculate gross profit per trade
```
Example: Average trade makes +12% gross
```

**Step 2**: Deduct market tax
```
Gross:           +12%
- Spread:        -3.5%
- Commission:    -0.4%
- Stop slippage: -0.5% (averaged)
= Net:           +7.6%
```

**Step 3**: Evaluate
```
Net profit +7.6% per trade = GOOD
Still profitable after market tax
Strategy has real edge
```

**If net profit was negative or <2%**: Strategy doesn't have enough edge, needs improvement.

#### Position Sizing With Market Tax

**Wrong approach**: Size based on gross backtest results
```
Backtest shows +$800/day gross
Trade 5 contracts to make $4,000/day
Reality: Lose money (market tax ate all profit)
```

**Right approach**: Size based on NET backtest results (after market tax)
```
Backtest shows +$800/day gross
After market tax: +$600/day net
Trade 1 contract, expect $600/day
Validate over 50 trades
If validated, scale to 2 contracts ($1,200/day)
```

#### Setting Profit Targets

**Account for market tax in your goals**:

```
Target: Make $500/day net profit

Working backwards:
$500/day ÷ 10 trades = $50 net per trade
$50 = 10% net on $500 option

Add market tax (4%):
10% net + 4% tax = 14% gross edge required

Your signals must generate 14% gross profit per trade
to net $500/day after market tax
```

**Reality check**:
- If your gross edge is only 8%, you'll net 4% after tax
- On $500 options, that's $20/trade, $200/day
- You can't achieve $500/day without higher gross edge or more trades

### The Bottom Line

**Market tax is unavoidable overhead** - the cost of participating in liquid markets:
- ~4% per trade (spreads + commissions + slight slippage)
- Percentage stays constant regardless of position size
- Can't be eliminated, only accepted

**Your job as a trader**:
1. Build signals/strategy with gross edge > 5%
2. Deduct market tax from backtest results
3. If still profitable → you have real edge
4. Go live, validate with small size
5. Scale up while maintaining edge

**What to focus on**:
- ✅ Signal quality (bigger gross edge)
- ✅ Trade management (higher win rate, better exits)
- ✅ Qualification logic (filter bad trades)
- ✅ Volume (more trades = more revenue)
- ❌ Shaving pennies off commissions
- ❌ Obsessing over unavoidable costs

**Simple truth**: Every business has overhead. Successful businesses generate enough gross profit to cover overhead and make money. Trading is no different.

**Profitability formula**:
```
Gross Edge > Market Tax + Desired Profit = Success
```

If your backtest shows 15% gross edge per trade, you'll net ~11% after market tax. That's excellent. The 4% market tax is just the price of admission - accept it, factor it in, and focus on building bigger edge.

## TradingView Indicator Repainting

Indicator repainting is when signals change, move, or disappear after they initially appear on the chart. This makes backtesting results unrealistic and can lead to massive disappointment when trading live. Understanding and preventing repainting is **critical** for valid strategy testing.

### What Is Repainting?

**Repainting occurs when**:
- A signal appears on historical data at a different time/price than it would have in real-time
- A signal disappears from the chart after initially appearing
- A signal's properties (direction, confidence, price level) change after bar close
- An indicator uses future data that wasn't available when the signal generated

**Why It Matters**:
- **Backtests look amazing**: Repainting indicators appear to catch every move perfectly
- **Live trading fails**: Real-time signals don't match historical ones
- **Wasted time and money**: Strategies built on repainting indicators have no real edge

### Common Causes of Repainting in Pine Script

#### 1. No Bar Confirmation Check

**❌ BAD - Repaints**:
```pine
if close > ta.ema(close, 20)
    label.new(bar_index, low, "BUY", color=color.green)
```

During real-time bar development, `close` changes continuously. Signal appears and disappears as price moves.

**✅ GOOD - Non-Repainting**:
```pine
if barstate.isconfirmed and close > ta.ema(close, 20)
    label.new(bar_index, low, "BUY", color=color.green)
```

Signal only appears when bar closes with final values.

#### 2. Using `security()` with Future Data

**❌ BAD - Repaints**:
```pine
htfClose = request.security(syminfo.tickerid, "D", close)  // Default lookahead
if close > htfClose
    // Signal uses data from future daily bar
```

**✅ GOOD - Non-Repainting**:
```pine
htfClose = request.security(syminfo.tickerid, "D", close, lookahead=barmerge.lookahead_off)
if close > htfClose
    // Only uses completed daily bars
```

#### 3. Calculations That Change Historical Values

**❌ BAD - Repaints**:
```pine
var float highestHigh = 0.0
if high > highestHigh
    highestHigh := high  // Changes on every bar, affects historical signals
```

When a new high is reached, all previous signals that used `highestHigh` recalculate with the new value.

**✅ GOOD - Non-Repainting**:
```pine
highestHigh = ta.highest(high, 20)  // Lookback is fixed, historical values don't change
```

#### 4. Strategy `calc_on_every_tick=true`

**❌ BAD - Repaints**:
```pine
strategy("My Strategy", overlay=true, calc_on_every_tick=true)
// Recalculates on every tick, signals change during bar
```

**✅ GOOD - Non-Repainting**:
```pine
strategy("My Strategy", overlay=true, calc_on_every_tick=false)
// Only calculates at bar close
```

#### 5. Next-Bar Confirmation Without Proper Logic

**❌ BAD - Subtle Repainting**:
```pine
// Detects pattern and draws immediately
if bullishEngulfing
    label.new(bar_index, low, "BUY")
```

Pattern might be detected mid-bar and then fail before bar close.

**✅ GOOD - Non-Repainting**:
```pine
// Detects pattern on bar N
var int pendingBar = na
if bullishEngulfing
    pendingBar := bar_index

// Confirms on bar N+1 at close
if not na(pendingBar) and bar_index == pendingBar + 1 and barstate.isconfirmed
    if high > high[1]  // Confirmation condition met
        label.new(pendingBar, low[1], "BUY")
    pendingBar := na
```

### Design Principles for Non-Repainting Indicators

#### 1. Use `barstate.isconfirmed` for Signals

Always check `barstate.isconfirmed` before drawing signals or sending alerts:

```pine
if mySignalCondition and barstate.isconfirmed
    label.new(bar_index, low, "SIGNAL")
    alert("Signal detected", alert.freq_once_per_bar)
```

**Why**: Ensures you're using final bar values, not mid-bar fluctuations.

#### 2. Use `alert.freq_once_per_bar` for Alerts

**✅ GOOD**:
```pine
alert("Buy signal", alert.freq_once_per_bar)
```

Fires once at bar close, matching historical behavior.

**❌ BAD**:
```pine
alert("Buy signal", alert.freq_all)
```

Fires on every tick, can trigger multiple times per bar.

#### 3. Implement Next-Bar Confirmation

For pattern-based strategies, confirm on the NEXT bar:

```pine
// Bar N: Detect pattern
var int patternBar = na
var float patternPrice = na

if myPattern and barstate.isconfirmed
    patternBar := bar_index
    patternPrice := close

// Bar N+1: Confirm with follow-through
if not na(patternBar) and bar_index == patternBar + 1
    if close > patternPrice  // Confirmation logic
        // Draw signal at patternBar, not current bar
        label.new(patternBar, low[1], "CONFIRMED")
    patternBar := na
```

**Why**: Prevents signals from appearing on patterns that fail immediately.

#### 4. Avoid Recalculating Historical Variables

```pine
// ❌ BAD - Changes historical values
var float myLevel = close
if close > myLevel
    myLevel := close

// ✅ GOOD - Fixed lookback, stable historical values
myLevel = ta.highest(close, 50)
```

#### 5. Test with `barstate.isconfirmed` for Data Collection

When building arrays or historical data:

```pine
var array<float> atrHistory = array.new_float(0)

if barstate.isconfirmed  // Only add on confirmed bars
    array.push(atrHistory, ta.atr(14))
    if array.size(atrHistory) > 100
        array.shift(atrHistory)
```

**Why**: Ensures historical data matches what was available at bar close.

### Analysis: PB Reversals Indicator (`indicators/reversals.pine`)

**Verdict**: ✅ **95% Non-Repainting** - Well-designed with strong confirmation logic.

#### What It Does Right

1. **Confirmed bar data collection** (line 268-271):
```pine
if barstate.isconfirmed
    array.push(condAtrHistory, condATR)
```
Only updates ATR history on confirmed bars.

2. **Next-bar confirmation** (line 1109):
```pine
if not na(pendingBar) and bar_index == pendingBar + 1
```
Patterns detected on bar N are confirmed on bar N+1.

3. **Proper alert frequency** (line 1318):
```pine
alert(alertMsg, alert.freq_once_per_bar)
```
Alerts fire once per bar at close.

4. **No future data**: No `security()` calls with lookahead, no forward-looking references.

5. **Standard TA functions**: Uses `ta.ema()`, `ta.atr()`, `ta.dmi()` which don't repaint.

6. **CSV export protected** (line 1321):
```pine
if barstate.isconfirmed and showCsvTable
```

#### Minor Timing Consideration

**Line 1305-1318**: Signal drawing doesn't check `barstate.isconfirmed`:
```pine
if not na(map.size(pendingDrawConfidence)) and map.size(pendingDrawConfidence) > 0
    for barIdx in map.keys(pendingDrawConfidence)
        f_drawReversalSignal(barIdx, price, conf, isBull, tip)
```

**Impact**:
- Labels might flicker during real-time bar development
- Historical signals are correct (bars processed with final values)
- Alerts still fire correctly at bar close
- **Not a backtesting concern** - confirmation conditions are monotonic (once `high >= threshold`, it stays true)

#### Optional Improvement

For perfect visual non-repainting in real-time, add at line 1305:

```pine
if not na(map.size(pendingDrawConfidence)) and map.size(pendingDrawConfidence) > 0 and barstate.isconfirmed
```

This ensures labels only appear at bar close, matching alert timing exactly.

### Repainting Verification Checklist

Use this checklist when building or validating TradingView indicators:

#### Code Review Checklist

- [ ] All signals use `barstate.isconfirmed` before drawing/alerting
- [ ] All alerts use `alert.freq_once_per_bar` (not `alert.freq_all`)
- [ ] No `security()` calls without `lookahead=barmerge.lookahead_off`
- [ ] No `var` variables that recalculate and change historical values
- [ ] Pattern confirmation logic waits for next bar (if applicable)
- [ ] Historical data arrays only update on `barstate.isconfirmed`
- [ ] No forward-looking references (e.g., `close[1]` is future data on historical bars)
- [ ] Strategy doesn't use `calc_on_every_tick=true` (if strategy)

#### TradingView Replay Testing

**Test 1: Bar Replay Mode**
1. Load indicator on historical chart
2. Note signal locations and values
3. Enable TradingView Bar Replay (right-click chart → Bar Replay)
4. Rewind to before first signal
5. Step through bars one at a time
6. **Verify**: Signals appear at exact same bars/prices as non-replay

**Test 2: Real-Time vs Historical**
1. Run indicator live during trading session
2. Screenshot signals as they appear
3. Note exact time and price of each signal
4. At end of session, refresh chart (F5)
5. **Verify**: Signals haven't moved, disappeared, or changed

**Test 3: Multiple Timeframes**
1. Add indicator to 5min chart
2. Note signal locations
3. Change to 1min chart, then back to 5min
4. **Verify**: Signals are identical after timeframe change

**Test 4: Alert vs Visual**
1. Enable alerts for your indicator
2. Note when alerts fire (timestamp)
3. Compare to when labels appear on chart
4. **Verify**: Alert timing matches label appearance

#### Pine Script Code Patterns to Avoid

**🚫 Never use these patterns**:

```pine
// ❌ Drawing without confirmation
if myCondition
    label.new(bar_index, low, "SIGNAL")  // Missing barstate.isconfirmed

// ❌ Variable that changes history
var float lastHigh = 0.0
if high > lastHigh
    lastHigh := high  // All historical signals will recalculate

// ❌ Future data via security
htfData = request.security(syminfo.tickerid, "D", close)  // Uses future daily bars

// ❌ Alert spam
alert("Signal!", alert.freq_all)  // Fires every tick

// ❌ Strategy repainting
strategy("My Strategy", calc_on_every_tick=true)  // Recalculates on every tick
```

#### Pine Script Code Patterns to Use

**✅ Always use these patterns**:

```pine
// ✅ Confirmed bar signals
if myCondition and barstate.isconfirmed
    label.new(bar_index, low, "SIGNAL")

// ✅ Fixed lookback (doesn't change history)
lastHigh = ta.highest(high, 50)

// ✅ Proper security call
htfData = request.security(syminfo.tickerid, "D", close, lookahead=barmerge.lookahead_off)

// ✅ Once per bar alert
alert("Signal!", alert.freq_once_per_bar)

// ✅ Non-repainting strategy
strategy("My Strategy", calc_on_every_tick=false)

// ✅ Next-bar confirmation
var int pendingBar = na
if myPattern and barstate.isconfirmed
    pendingBar := bar_index

if not na(pendingBar) and bar_index == pendingBar + 1 and barstate.isconfirmed
    if confirmationCondition
        label.new(pendingBar, low[1], "CONFIRMED")
    pendingBar := na
```

### Quick Reference: Repainting vs Non-Repainting

| Aspect | ❌ Repainting | ✅ Non-Repainting |
|--------|--------------|------------------|
| **Signal drawing** | Immediate on condition | `barstate.isconfirmed` check |
| **Alerts** | `alert.freq_all` | `alert.freq_once_per_bar` |
| **Data source** | `security()` default | `security(..., lookahead_off)` |
| **Historical vars** | `var x := new_value` | `x = ta.function(lookback)` |
| **Confirmation** | Same bar as detection | Next bar after detection |
| **Strategy calc** | `calc_on_every_tick=true` | `calc_on_every_tick=false` |
| **Historical match** | Signals change/disappear | Signals stable and consistent |

### Testing Your Indicator Before Backtesting

**Minimum verification before trusting backtest results**:

1. **Run Bar Replay test** - Signals must match exactly
2. **Check code for `barstate.isconfirmed`** - Should be used for all signal generation
3. **Verify alert frequency** - Must be `alert.freq_once_per_bar`
4. **Watch live for one session** - Compare real-time to historical after refresh

**If any test fails**: Your indicator repaints. Fix it before using for backtesting or live trading.

### When in Doubt

**The Golden Rule**: If you're not sure if your indicator repaints, **assume it does** until proven otherwise.

**The Simple Test**:
1. Run indicator on historical data
2. Note signals
3. Use Bar Replay to step through same period
4. If signals are identical → non-repainting ✅
5. If signals differ → repainting ❌

### Resources

**TradingView Documentation**:
- [Repainting Indicators](https://www.tradingview.com/pine-script-docs/en/v5/concepts/Repainting.html)
- [Bar States](https://www.tradingview.com/pine-script-docs/en/v5/concepts/Bar_states.html)
- [Security Function](https://www.tradingview.com/pine-script-docs/en/v5/concepts/Other_timeframes_and_data.html)

**Key Pine Script References**:
- `barstate.isconfirmed` - True only when bar has closed
- `barstate.isrealtime` - True during real-time bars (useful for debugging)
- `alert.freq_once_per_bar` - Fire alert once at bar close
- `lookahead=barmerge.lookahead_off` - Disable future data in security()

### Bottom Line

**Repainting is the #1 reason backtests lie**. A repainting indicator will show perfect historical results that completely fail in live trading.

**For Keryx backtesting**:
- PB Reversals indicator is **non-repainting** (95% confidence)
- Signals you see historically match what would have occurred in real-time
- Backtest results are valid for strategy validation
- Use the checklist above for any future indicators

**Golden Rule**: Never backtest an indicator you haven't verified is non-repainting.
