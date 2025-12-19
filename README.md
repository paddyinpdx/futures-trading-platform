# Keryx Trading Validation System

A system for validating TradingView indicator signals using simulated 0DTE SPX options trading.

## Overview

Keryx receives alerts from TradingView indicators, optionally enriches confidence scores based on market context (levels, zones), and simulates options trades to validate signal quality.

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

## Features

- **Signal Reception**: Webhook endpoint for TradingView alerts
- **TTS Alerts**: Spoken alerts via Kokoro TTS
- **0DTE Simulation**: Realistic option price simulation with time decay
- **Trade Management**: Automated profit target and stop loss
- **Daily Reports**: Win rate, P&L, profit factor statistics
- **TV Replay Compatible**: Test strategies using TradingView's replay feature

## Quick Start

### 1. Clone and Setup

```bash
cd keryx

# Create config directory if needed
mkdir -p config
```

### 2. Configure Trading

Edit `config/trading.yml`:

```yaml
trading:
  enabled: true
  min_confidence: 75        # Minimum confidence to open trade
  profit_target_pct: 50.0   # Exit at 50% gain
  stop_loss_pct: 30.0       # Exit at 30% loss
  max_open_trades: 1
```

### 3. Start Services

```bash
# Start PostgreSQL and Keryx
docker-compose up -d

# View logs
docker-compose logs -f tts-service
```

### 4. Configure TradingView Alerts

Set webhook URL in TradingView: `http://YOUR_IP:8000/webhook/alert`

**Signal Alert Example (from PB Reversals):**
```
MES1! 5m Bullish pin bar at {{close}}, confidence 75
```

**Data Alert Example (from KDLI):**
```
STATIC|{{ticker}}|sett:{{plot_0}}|ph:{{plot_1}}|pl:{{plot_2}}
```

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

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/webhook/alert` | POST | Receive TradingView alerts |
| `/status` | GET | Service status |
| `/trades` | GET | Open trades |
| `/report` | GET | Daily report (optional `?report_date=2024-12-12`) |
| `/eod` | POST | Trigger end-of-day close and report |
| `/ws` | WebSocket | Real-time updates |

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

## Database Schema

```sql
-- Levels from indicators
levels (ticker, name, price, timestamp)

-- Zones (FVGs, order blocks)
zones (ticker, name, top_price, bottom_price, timestamp)

-- All received alerts
alerts (ticker, source, message, direction, confidence, price)

-- Simulated trades
trades (entry_price, entry_option_price, exit_price, exit_reason, pnl_pct)

-- Daily summaries
daily_reports (win_rate, total_pnl, profit_factor)
```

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
| `TZ` | `America/Los_Angeles` | Timezone |

For connecting from your local maching use `postgresql://localhost:keryx_dev@postgres:5440/keryx`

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
| SPX1 | SPX | 1m | Any alert() function call |
| PBR | SPX | 5m | Any alert() function call |
| KDL | MES, MNQ | 5m | Any alert() function call |
| MPL | MES, MNQ | 5m | Any alert() function call |
| FVG | MES, MNQ | 5m | Any alert() function call |
| MA | MES, MNQ | 5m | Any alert() function call |
| RVW | MES, MNQ | 5m | Any alert() function call |
| DVW | MES, MNQ | 5m | Any alert() function call |

**Total: 14 alerts** (2 SPX + 6 indicators × 2 symbols)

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
   - Enter your Keryx webhook endpoint: `http://localhost:PORT/webhook`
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

## Setting Up Alerts

Alerts that merely pass dynamic and static market data to Keryx are coded as `alertcondition`, and will appear
as options in the second Condition dropdown menu of the TV Alert dialog. Select the condition "STATIC" or "DYNAMIC",
then select "once per bar" as the trigger. In the Notifications tab, deselect all but the Webhook.

Actionable trade alerts are the normal Condition: "any alert() function call". For these you want to enable additional
notifications.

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

## Future Enhancements

- [ ] Schwab API integration for real 0DTE prices
- [ ] Enrichment rules engine
- [ ] LLM analysis layer
- [ ] Real trade execution
- [ ] Multi-timeframe signals
