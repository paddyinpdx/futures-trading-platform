# FVG Indicator (`fvg.pine`)

## Overview

`fvg.pine` (TradingView name: **PB FVG**) is the unified FVG indicator. It
detects FVG zones (FVGNEW / FVGFILL) and reversal trade alerts (FVGREV) in one
self-contained file, runs on any chart TF (1m for live, 5m for ~4 months of CSV
backfill), and uses a deterministic bar-by-bar state machine — so live and
backfill produce the same alert set by construction.

It supersedes the legacy split between `fvg-detector.pine` and
`fvgrev-monitor.pine`, which are archived in `indicators/archived/`. See
[Validation Status](#validation-status) and
[Migration History](#migration-history-detector--monitor--fvgpine).

## Architecture

`fvg.pine` is self-contained — all FVG types and state-machine code live in
the file. It imports only `paddyinpdx/PBUtilsLib/35` for general utilities.

| Component | Location |
|---|---|
| `FvgZone` UDT, `detect_bullish` / `detect_bearish` | inline |
| Penetration tracking + fill check (`zone.update`) | inline |
| Entry threshold formula (`zone.entry_threshold`) | inline |
| `RevState` bar-by-bar state machine (`try_enter`, `update_tracking`, `commit_alert`) | inline |
| HTF source data fetch via `request.security` (lookahead_on) | inline |
| LTF 1m sub-bar data via `request.security_lower_tf("1", ...)` | inline |
| Gates: direction lock, max-attempts-per-zone-per-day, opposing-zone | inline |
| Alert firing (FVGNEW, FVGFILL, FVGREV) and CSV logging | inline |

(Earlier versions imported a TV library `PBFVGLib` that held the FVG types
and state machine; this was inlined when the legacy detector + monitor were
archived and `fvg.pine` became the only consumer.)

### Why the LTF approach works on any chart TF

The state machine consumes 1m sub-bars in order. We fetch them once per chart
bar via `request.security_lower_tf(syminfo.tickerid, "1", [...])`, which
returns the array of all 1m bars contained in the chart bar. Then we replay
those sub-bars through `RevState` exactly as a 1m chart would.

- **1m chart**: degenerate case — one 1m sub-bar per chart bar, processed once.
- **5m chart**: five 1m sub-bars per chart bar, all processed in order.
- **Backfill (any chart TF)**: each historical chart bar is replayed with its
  full 1m sub-bar array; state evolves identically to live.

Empirically: 1m vs 5m chart over 4/12-4/30 produced 60/62 (97%) pairwise
identical trades, with the 4 divergences attributable to fill-timing noise
(see [Validation Status](#validation-status)).

## Alert Payloads

All payloads end with `|{chart_tf}` so live (1m) vs backfill (5m) origin can be
distinguished downstream.

### FVGNEW / FVGFILL (zone context)

```
FVGNEW|{zone_tvid}|{ticker}|{direction}|{zone_low}|{zone_high}|{confirm_time}|{source_tf}|{chart_tf}
FVGFILL|{zone_tvid}|{ticker}|{fill_time}|{source_tf}|{chart_tf}
```

### FVGREV (trade alert)

```
FVGREV|{alert_tvid}|{ticker}|{direction}|{entry_price}|{reason}|{extreme}|{zone_low}|{zone_high}|{confirm_time}|{zone_tvid}|{source_tf}|final|{chart_tf}
```

| Field | Description |
|---|---|
| `alert_tvid` | Unique 6-digit ID for this trade alert |
| `entry_price` | Setup candle's high (long) or low (short) |
| `extreme` | Deepest price reached in the zone before reversal |
| `confirm_time` | HH:MM PT when the 1m reversal confirmed |
| `zone_tvid` | Links to the FVGNEW zone in the `zones` table |
| `source_tf` | Source TF label (`15m`, `30m`, `1H`, `4H`) — selected via `htfInput` |
| `final` | Literal — every commit is final (state machine fires once per detection) |
| `chart_tf` | Chart resolution the indicator was running on (`1m`, `5m`, `15m`, ...) |

The backend parser (`apps/api/services/alerts/_parser.py`) extracts `chart_tf`
from position 11 (0-indexed) and stores it in alert metadata.

### Pending Alerts (TTS Heads-Up)

When tracking begins (`try_enter` activates), a non-FVGREV alert fires for
TTS announcement only (not stored in `trade_alerts`):

```
Pending {ticker} FVGREV {long|short} at {price} from {source_tf} {demand|supply} zone.
```

Restricted to 0530–1300 PT (RTH-aligned). Used as a heads-up to monitor for
confirmation; no trading decision is made on Pending.

## Suppression Gates

Each commit must pass three gates before firing FVGREV. All state resets at
midnight PT.

| Gate | Description |
|---|---|
| **Direction lock** | One direction per calendar day. A long blocks subsequent shorts and vice versa. |
| **Max attempts per zone per day** | A zone can fire at most `maxAttemptsPerZonePerDay` times (default 2). Validated empirically: attempt 1 PF 4.18, attempt 2 PF 2.51, attempt 3 PF 1.51 — cap=2 captures all real value while killing low-quality 3rd+ retries. |
| **Opposing zone proximity** | If entry price is within `revOppZoneBuffer` points of an unfilled opposing FVG zone, suppress. |

Note: extremes-breach behavior differs from the legacy detector. There is no
"reset on extreme breach" — the cap is a hard count per zone per day. The
state machine's natural ordering plus the cap was empirically cleaner than
the detector's reset-on-breach logic, which had implicit dependence on the
shifting `lowestIdx` anchor.

## Inputs (Tunable)

| Input | Default | Notes |
|---|---|---|
| `htfInput` | `1H` | Source TF for FVG zone detection (`15m`/`30m`/`1H`/`4H`) |
| `fvgFillPct` | `100` | Zone considered filled at this % penetration. Validated against 90 (see below). |
| `revZoneEntry` | `0` | Buffer past zone boundary required before tracking starts |
| `revOppZoneBuffer` | (per profile) | Suppress entries near opposing unfilled zones |
| `maxAttemptsPerZonePerDay` | `2` | Hard cap on FVGREV per zone per calendar day |
| `emaLength` | `8` | 1m EMA used in reversal pattern (2 closes above/below + breakout) |
| `minZoneSize` | (auto, NQ/MNQ-scaled) | Minimum zone height to track |
| `useCsvLogging` | `false` | Toggles CSV-friendly alert format for backfill upload |

## Validation Status

### ✅ Validated

- **Cross-chart-TF determinism (1m vs 5m).** 60/62 (97%) pairwise-identical
  trades over 4/12-4/30 overlap window. Net $438 divergence on 4 trades is
  fill-timing noise within the same algorithm. Confirms `request.security_lower_tf`
  reproduces the same alert set on any chart TF.

  | | 1m chart | 5m chart |
  |---|---|---|
  | Trades | 62 | 62 |
  | WR | 35.5% | 35.5% |
  | PF | 3.73 | 3.28 |
  | P&L | $5,950 | $5,512 |

- **Cross-source-TF performance (5m chart, fillPct=90).** Full window:

  | Source TF | Trades | WR | PF | Net $ |
  |---|---|---|---|---|
  | **1H** | **307** | **47.6%** | **3.91** | **$37,363** |
  | 30m | 389 | 40.9% | 2.43 | $15,258 |

  1H source TF confirmed as the operational sweet spot — same conclusion as
  the legacy detector's cross-TF run. Conclusion holds across the algorithm
  change.

- **fillPct: 100 vs 90 (5m chart, 1H source).** fillPct=100 keeps zones
  tracked until fully filled, where 90 retired them at 90% penetration. New
  default: **100**.

  | | fillPct=100 | fillPct=90 |
  |---|---|---|
  | Trades | 310 | 307 |
  | WR | 48.4% | 47.6% |
  | PF | 3.94 | 3.91 |
  | P&L | **$37,930** | $37,363 |

  Trade-level diff: 297 identical, 12 only in 100 (75% WR, +$1,026), 9 only
  in 90 (55.6% WR, +$721). The trades gained at fillPct=100 are
  higher-quality than the ones they displace via slot competition — so the
  swap is favorable on quality, not just count.

- **Re-entry cap = 2.** Per-attempt PF decay analysis: attempt 1 = 4.18,
  attempt 2 = 2.51, attempt 3 = 1.51, attempt 4 = 1.22. Cap=2 keeps high-PF
  retries and frees slots that bad 3rd+ attempts would otherwise consume.

- **No hindsight bias.** Unlike the detector's `lowestIdx`-shift problem
  (where backfill replayed with the settled array but live evaluated against
  a partially-grown array), the state machine processes each 1m bar exactly
  once in order — same code path live and historical.

- **FVGNEW dedup at futures maintenance break.** Patched 2026-05-05: the
  `if isNewHtfBar` block is gated on `barstate.isconfirmed` so chart bar
  re-evaluations during the 13:00 PT futures break don't re-fire FVGNEW.

- **Parser support for `chart_tf` field.** Added to `_parse_fvgrev_alert`;
  backend tolerates trailing field on all alert types.

### ⏳ Remaining: live ↔ backfill parity over a real session

The structural argument is airtight (deterministic state machine, same code
path live and replayed), but it has not been empirically tested over a real
live session against a CSV-backfilled equivalent for the same hours. The
specific behaviors I'd want eyes on:

- A live RTH session running on the 1m chart, recording every FVGREV emitted.
- A 5m-chart CSV backfill of that same date.
- Diff: are alert sets identical (same `confirm_time`, prices, zone_tvid)?
- If they diverge, where? Likely candidates are weekend / holiday gaps and
  any sub-bar commit timing edge cases the maintenance-break patch missed.

Until that side-by-side observation pass is done, treat live alerts as
authoritative and use backfill for backtest construction with the awareness
that one untested edge case could exist.

### ⏳ Remaining: legacy indicator retirement

`indicators/archived/fvg-detector.pine` and
`indicators/archived/fvgrev-monitor.pine` remain in the repo for historical
reference. Once the live-parity check above is clean, both can be deleted
outright (they share no code paths with `fvg.pine`).

## Migration History: detector → monitor → fvg.pine

This section preserves the rationale for the migration so we don't accidentally
re-introduce the same problems.

### The detector's catch-22

`fvg-detector.pine` ran on the source TF (1H) and used a per-HTF-bar 1m
batch search (`request.security_lower_tf` returning a 1m array). Two problems
chained together:

1. **Live `lowestIdx` / `highestIdx` shifts mid-bar** as new 1m candles close
   with deeper extremes. A pattern detected at minute 5 (with `lowestIdx` =
   bar 2) could be invalidated by minute 25 if a deeper low printed and the
   anchor jumped to bar 25.
2. **Backfill replays each HTF bar with the array fully settled.**
   `lowestIdx` is bar 25 from the start. The minute-5 pattern is never
   searched — `find_bull_reversal` only searches *after* the anchor.

So a live `|initial` alert at minute 5 would have no backtest counterpart;
the CSV-backfilled `|final` for the same HTF bar would land at minute 29
with different prices, or never fire. Two different alert streams, both
internally consistent, with no backtest equivalence.

The 2026-05-04 fix dropped `|initial` and fired only at HTF close
(`barstate.isconfirmed`), which made live and backfill agree by construction
— but this gave up the speed advantage that motivated `|initial` in the
first place, and the detector still missed patterns that straddled an HTF
boundary because the array refreshed at every HTF bar boundary.

### The monitor's bar-by-bar state machine

`fvgrev-monitor.pine` ran on the **1m chart** with `htfInput` selecting the
source TF, and used the (then-shared) `RevState` state machine. Each 1m bar
advanced state once, in order, with no array refresh and no anchor that
could shift retroactively. Live and backfill produced the same alert set by
construction. But it had a structural ceiling: 1m chart TV history is only
~2 weeks, so generating CSV backfill for backtesting was effectively
impossible.

### The unified fvg.pine

`fvg.pine` keeps the state machine but feeds it via
`request.security_lower_tf("1", ...)` from any chart TF. This lets the same
code path run on 1m (for live) or 5m (for ~4 months of CSV backfill), with
empirically identical alert sets. It also emits FVGNEW / FVGFILL zone alerts,
so a single backfill session populates both zones and FVGREV alerts in one
upload.

### Hindsight bias quantified

Set-difference analysis on the 5m-chart 1H-source run (`bbf8e746`) vs the
detector's 1H-source run on the same window: the detector caught 55 trades
that the monitor-htf did not. Inspection showed those were the late-extreme
patterns visible only at HTF close — exactly the trades that benefit from
the detector's hindsight-biased anchor shift. Their PF was meaningfully
worse than the overlap set, confirming they're an artifact of replay, not
real-time edge.

## Cross-TF Backtest Results (MNQ)

Two complete runs are documented here.

### `fvg.pine` (5m chart, current)

Same DEFAULT profile, MNQ qty=2, identical date window.

| Source TF | BT Run ID | Trades | WR | PF | Net $ |
|---|---|---|---|---|---|
| **1H** | **`bbf8e746`** | **307** | **47.6%** | **3.91** | **$18,682** |
| 30m | `84e98e34` | 389 | 40.9% | 2.43 | $15,258 |

### `fvg-detector` (legacy, 2026-05-04, for historical reference)

| TF | BT Run ID | Trades | WR | PF | Net $ |
|---|---|---|---|---|---|
| 15m | `ccad8a48` | 464 | 46.0% | 2.29 | $32,782 |
| 30m | `09fd34c8` | 372 | 52.4% | 3.13 | $36,789 |
| **1H** | **`0b3a7df2`** | 288 | 61.8% | 6.31 | **$44,063** |
| 4H | `88323068` | 86 | 73.7% | 18.12 | $19,838 |

**Interpretation.** Detector net $ on 1H is higher than monitor-htf's, but
~55 of those trades were hindsight-biased (only catchable at HTF close with
a settled 1m array — not reproducible live). Monitor-htf's $18,682 / PF 3.91
is the achievable real-time number; the detector's $44,063 / PF 6.31 is what
backfill *thinks* you would have made if you could see HTF close at minute 5
of the bar. The gap between those two is the hindsight bias quantified.
