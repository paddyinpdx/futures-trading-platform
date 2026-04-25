# FVG Detector Indicator (`fvg-detector.pine`)

## Overview

The FVG (Fair Value Gap) detector runs on a 1H-4H TradingView chart. It detects FVG zones and generates two types of alerts:

- **FVGNEW** — context alert when a new FVG zone is confirmed
- **FVGREV** — trade alert when price reverses from an FVG zone

Zone detection uses the classic 3-candle FVG pattern (gap between candle 1's high/low and candle 3's low/high). Zones must meet a minimum size threshold (`minZoneSize`, auto-scaled 2.5x for NQ/MNQ).

## Architecture

The indicator imports `paddyinpdx/PBFVGLib/4` for shared detection logic.
What lives where:

| Component | Source |
|---|---|
| `FvgZone` UDT, `detect_bullish` / `detect_bearish` | lib |
| Penetration tracking + fill check (`zone.update`) | lib |
| Entry threshold formula (`zone.entry_threshold`) | lib |
| Lower-TF batch reversal helpers (`find_extremes`, `find_bull_reversal`, `find_bear_reversal`) | lib |
| Pending → confirmed mid-bar zone detection | inline (indicator-specific) |
| Gates: opposing-zone, `todayDirection`, `alertedZones`, midnight PT reset | inline |
| Visual handles via parallel `ZoneVis` array | inline |
| Alert firing (FVGNEW, FVGREV) and CSV logging | inline |

A companion indicator `fvgrev-monitor.pine` runs on a 1m chart for live trade
visualization. It uses the lib's bar-by-bar reversal state machine
(`RevState`, `try_enter`, `update_tracking`, `commit_alert`) — different
runtime model from the 1H's lower-TF batch search, but shared zone primitives.
The monitor does **not** fire alerts; this 1H indicator remains the
authoritative alert source.

See `plans/fvg-detector-lib-adoption.md` for the phased lib-adoption history.

## FVGREV: 1-Minute Reversal Detection

The indicator pulls **1-minute candle data** within each higher-timeframe bar using `request.security_lower_tf` (closes, lows, highs, and 8-period EMA). Reversal detection runs on every tick, not just confirmed bars, so alerts can fire mid-bar.

### Three-Phase Process

#### Phase 1: Zone Touch (Tracking Begins)

Price must reach an unfilled FVG zone boundary to start tracking:

- **First visit**: price must touch the zone's upper boundary (demand) or lower boundary (supply), optionally penetrating by `revZoneEntry` points
- **Re-visit**: price must go deeper than the previous deepest penetration by `revDepthBuffer` points (prevents repeated alerts at the same depth)

Once the threshold is met, the indicator enters tracking mode for that zone and begins recording the extreme price (lowest low for demand, highest high for supply).

#### Phase 2: 1m EMA Reversal Pattern

While tracking, the indicator scans the 1-minute candles within the current HTF bar for a two-part pattern:

**Bullish (long from demand zone):**
1. Find the **lowest low** among all 1m candles in the bar — this anchors the search
2. **Setup**: Starting after that low, find 2 consecutive 1m candles that both **close above their 8 EMA**. Record the high of the 2nd candle ("setup high")
3. **Follow-through**: Find a subsequent 1m candle that **closes above the setup high**

**Bearish (short from supply zone):** Mirror image — find the highest high, then 2 consecutive closes below 8 EMA, then a close below the setup low.

#### Phase 3: Suppression Checks and Alert

Before firing, the confirmed reversal must pass several filters:

| Check | Description |
|-------|-------------|
| **Zone integrity** | If price blew through the far side of the zone (e.g., low < zone bottom for a long), the setup is invalidated |
| **Opposing zone proximity** | If entry price is within `revOppZoneBuffer` points of an unfilled opposing FVG zone, the alert is suppressed |
| **Direction lock** | Only one direction per calendar day (midnight PT reset). A long blocks subsequent shorts, and vice versa |
| **One-per-zone-per-day** | A zone can only fire once per day, unless price exceeds the prior alert's extreme (implying a stop-out), which resets it |

If all checks pass, the FVGREV alert fires.

### Alert Payload

```
FVGREV|{alert_tvid}|{ticker}|{direction}|{entry_price}|{reason}|{extreme}|{zone_low}|{zone_high}|{confirm_time}|{zone_tvid}
```

| Field | Description |
|-------|-------------|
| `alert_tvid` | Unique 6-digit ID for this trade alert |
| `entry_price` | The setup candle's high (long) or low (short) — the structural level that was broken |
| `extreme` | Deepest price reached in the zone (used as `cancel_pending_price` / stop reference) |
| `zone_low`, `zone_high` | Zone boundaries (present in the pipe message but **not consumed** by the backend — zone TVID is used for lookup instead) |
| `confirm_time` | HH:MM PT when the 1m reversal confirmed |
| `zone_tvid` | Links to the FVGNEW zone in the `zones` table |

### Deepest Penetration Tracking

Each zone tracks its `deepest` penetration value. This persists across tracking attempts within a session:

- After a failed reversal (zone blown through) or a successful alert, the extreme is saved back to the zone
- On re-visit, the entry threshold uses this saved value plus `revDepthBuffer`, requiring price to go deeper
- Resets at midnight PT along with all other tracking state

### State Resets

All reversal tracking state resets at midnight Pacific Time:
- Alerted zone lists (per-zone-per-day dedup)
- Direction lock
- Alert counter
- Active tracking state (demand/supply)

## Known Behavior: HTF Boundary Reset

The lower-TF 1m search refreshes its array on each new HTF bar — `lowestIdx`
(or `highestIdx` for shorts) is recomputed against only the current HTF bar's
1m candles. This means a setup → confirm pattern that **straddles an HTF bar
boundary** (e.g., the 2 closes above EMA happen at the end of one 1H bar and
the breakout candle is in the next 1H bar) won't be detected by this indicator.

The vast majority of patterns develop within a single HTF bar so this is rarely
material, but it's the structural reason `fvgrev-monitor.pine`'s bar-by-bar 1m
state machine occasionally produces alerts at slightly different times — its
tracking persists across HTF boundaries.

Both indicators use the same setup → confirm rule (2 consecutive 1m closes
above/below the 8 EMA after the extreme, then a close beyond the setup
candle's high/low) — only the search window differs.
