# FVG Indicator (`fvg.pine`)

## Overview

`fvg.pine` (TradingView name: **PB FVG**) is the unified FVG indicator. It detects
FVG zones (FVGNEW / FVGFILL) and trade alerts (FVGREV reversals + FVGCBO compression-
breakouts), carries an on-chart [gauge trade engine](#gauge-trade-engine) for fast
policy iteration, runs on any chart TF (1m for live, 5m for ~4 months of CSV backfill),
and uses a deterministic bar-by-bar kernel (shared via `PBUtilsLib`) — so live and
backfill produce the same alert set by construction.

It supersedes the legacy split between `fvg-detector.pine` and
`fvgrev-monitor.pine`, which are archived in `indicators/archived/`. See
[Validation Status](#validation-status) and
[Migration History](#migration-history-detector--monitor--fvgpine).

## Architecture

`fvg.pine` imports `paddyinpdx/PBUtilsLib/60` (`as utils`), which holds the shared
primitives — the `FvgZone` / `RevState` UDTs, FVG detection, the EMA-2/2 reversal
kernel, `market_structure()`, and `f_htf_bar()`. The indicator wires those together
and owns the visuals, payloads, gates, and the on-chart gauge trade engine.

| Component | Location |
|---|---|
| `FvgZone` UDT, `detect_bullish` / `detect_bearish`, `zone.update` / `entry_threshold` | `utils` (lib) |
| `RevState` EMA-2/2 reversal kernel (`try_enter_bull` / `_bear`, `update_tracking`, `commit_alert`) — parallel per-direction trackers | `utils` (lib) |
| HTF bars aggregated from CHART bars (`f_htf_bar`) — the determinism keystone, no `request.security` | `utils` (lib) |
| Market structure BOS/CHoCH (`market_structure`) — chart-bar pivots | `utils` (lib) |
| Zone visuals, pending/forming boxes, status + zone-list tables | inline |
| Gates (opposing-zone, LRC opp-band, zone-distance), payloads + CSV logging | inline |
| LRC σ-channel + LRCTAG kernel, FVGCBO trigger | inline |
| Gauge trade engine (single slot: FVGREV / FVGCBO / LRCTAG) | inline |

(History: the FVG/reversal code was once a separate `PBFVGLib` library shared by the
legacy `fvg-detector.pine` + `fvgrev-monitor.pine`; it was re-extracted into
`libs/utils.pine` so `fvg.pine`, `linear-regression-channel.pine`, and
`pivot-tracker.pine` share one kernel.)

### Why backfill == live (determinism)

Detection and the reversal kernel run **once per CLOSED chart bar** on native chart
bars — there is no `request.security_lower_tf` sub-bar replay and no developing-bar
read. HTF zones are built from chart bars aggregated by `f_htf_bar` (since the chart
TF divides the source TF, an HTF bar's high/low IS the running max/min of its chart
bars), so historical recalc, bar-replay, and live produce byte-identical state. The
reversal TF therefore **equals the chart TF**.

**The one rule:** pick ONE chart TF and use it for BOTH live and backfill — e.g. 5m
for ~3 months of TV history, or 1m for max reversal responsiveness over ~2 weeks.
`backfill == live` holds even across chart TFs that divide the HTF — a closed HTF bar's
OHLC is the same whether aggregated from 1m or 5m chart bars — so live (1m) and backfill
(5m) agree by construction. (The only `request.security` calls remaining are `lookahead_on`
reads for the 5m/15m **visual** zone overlays — they never feed trade detection. The
FVGREV power-candle negation gate also aggregates its 1h bars from closed chart bars via
`timeframe.change("60")`, not `request.security` — see `f_neg_*` in `fvg.pine`; it was the
last security read on the trade path and repainted realtime↔historical even at a fixed
chart TF, flipping the `gated` flag between live and backfilled copies of the same alert.)

This deterministic redesign superseded an earlier `request.security_lower_tf` +
`lookahead_on` detection path whose historical-vs-realtime divergence is documented,
for historical context only, under [Chart-State Divergence](#chart-state-divergence-historical).

## Alert Payloads

Pipe-delimited; every payload carries `{chart_tf}` so Keryx can distinguish live
(1m) vs backfill (5m) origin. The two trade-opening payloads (FVGREV, FVGCBO) end
with a trailing `{json}` blob of sweepable gate/context metadata that the parser
lifts into `trade_alert.metadata` (the indicator never gates on it — pure detector).

### FVGNEW / FVGFILL (zone created / closed)

```
FVGNEW |{zone_tvid}|{ticker}|{direction}|{zone_high}|{zone_low}|{source_tf}|{chart_tf}
FVGFILL|{zone_tvid}|{ticker}|{direction}|{zone_high}|{zone_low}|{source_tf}|{chart_tf}
```

`direction` is `demand` / `supply`. For supply, `zone_high` = low of bar 2 ago,
`zone_low` = high of the impulse-down bar (demand is the mirror). FVGFILL fires when
penetration crosses `fvgFillPct` of zone height.

### FVGREV (trade alert — demand/supply zone reversal)

```
FVGREV|{alert_tvid}|{ticker}|{direction}|{entry}|{reason}|{extreme}|{zone_low}|{zone_high}|{confirm_ts}|{zone_tvid}|{source_tf}|final|{chart_tf}|{zone_age_min}|{json}
```

| Field | Description |
|---|---|
| `alert_tvid` | 6-digit ID from `generate_tvid()`. **Not globally unique** — see [TVID collision](#tvid-collision-correlate-by-bounds). |
| `direction` / `reason` | `bullish`+`Demand zone reversal` or `bearish`+`Supply zone reversal` |
| `entry` | Setup candle's high (long) / low (short) |
| `extreme` | Deepest price reached in the zone before reversal |
| `confirm_ts` | HH:MM PT of the confirm bar |
| `zone_tvid` | Links to the FVGNEW zone (hour-of-day id — not unique, correlate by bounds) |
| `source_tf` / `chart_tf` | Detection TF (via `htfInput`) / chart resolution the indicator ran on |
| `final` | Literal — every commit is final (kernel fires once per detection) |
| `zone_age_min` | Zone age at confirm = `confirm − formTime` (`-1` if unresolved). See [Zone Lifecycle](#zone-lifecycle-started--forming--formed). |
| `json` | Trailing blob: `was_ec`, `zone_dist`, `nearest_same/opp_dist`, `slope_deg`, `confirm_rel_vol`, `lrc_mid/dev/slope/lower_dist/upper_dist` — sweepable gate inputs measured at confirm. |

### FVGCBO (trade alert — compression-breakout continuation)

```
FVGCBO|{tvid}|{ticker}|{dir}|{entry}|{zone_tvid}|{zone_low}|{zone_high}|{confirm_ts}|{source_tf}|{chart_tf}|{json}
```

A continuation entry (a coil breaks the b1 midpoint trend-side of the 8 EMA with a
zone behind it), peer of FVGREV. `json` carries the compression/breakout gate inputs
(`b1_body_ratio`, `b1_range_ratio`, `break_atr`, `zone_boundary`, rel-vol, …).

The parser (`apps/api/services/alerts/_parser.py`) lifts `chart_tf` + `zone_age_min`
+ the trailing JSON into `metadata`; payloads missing trailing fields degrade via an
`int()`/JSON guard.

### Pending Alerts (TTS heads-up)

When a 2/2-beyond-EMA **SETUP** locks in (`setupLevel` set, price poised to confirm),
a free-form text alert fires for TTS only (not stored in `trade_alerts`), gated by
`alertOnPending`:

```
Pending {ticker} FVGREV {long|short}, confirms {above|below} {setupLevel} from {source_tf} {demand|supply} zone.
```

## Gauge Trade Engine

The indicator carries an **on-chart single-slot trade simulator** ("the gauge") that
opens/closes one position from the alerts it detects, so setting and policy changes can
be ranked on-chart **before** a full Keryx backtest. It mirrors Keryx's single-slot
model but is idealized (next-open fills, one slot). **Gauge P&L is directional and
knock-on-inflated — never quote it as absolute.** Measure a change by A/B-toggling it
and haircutting the delta; the real verdict is a Keryx fold-BT.

**Three trade-opening sources compete for the one slot:**

| Source | Trigger | Marker | Stop |
|---|---|---|---|
| **FVGREV** | demand/supply zone EMA-2/2 reversal | green ▲ / red ▼ | `slPoints` (+ zone-anchored trailing) |
| **FVGCBO** | compression-breakout continuation (coil breaks b1 mid, trend-side of 8 EMA, zone behind) | green ▲ / red ▼ (type in tooltip) | tighter of `slPoints` / zone-boundary (`cbStopBuffer`) |
| **LRCTAG** | LRC σ-band tag → EMA-2/2 reversal (kernel ported from `linear-regression-channel.pine`) | blue △ | `slPoints` or far-edge (`lrcStopMode`) |

LRCTAG and FVGCBO are gauge-internal — they do **not** emit webhooks/CSV (the standalone
LRC indicator owns LRCTAG emission). Only FVGREV + FVGCBO emit alerts.

**Triangle colors (4):** green ▲ = long, red ▼ = short, **orange** = gated (blocked, not
taken — a warning), **yellow** = scratched (a manageable give-back, recolored at close +
booked $0). The alert *type* (FVGREV / early-confirm / FVGCBO) is in each triangle's
tooltip, not its color.

**Single-slot rule:** a confirmed alert into a free/opposite slot is **taken** (flip-
closing an open opposite at the fill); a same-direction alert while a trade is open is a
**marker only**. FVGREV + FVGCBO are one "FVG\*" book (either closes the opposing other).
LRCTAG vs FVG\* is governed by `lrcCrossClose`: `LRCTAG closes FVG*` (default — matches
Keryx's LRCTAG>FVG precedence), `FVG* closes LRCTAG`, or `Only close own type` (an
un-closeable opposing cross-type trigger yields, slot held). Same-bar opposite ties
resolve by fill order FVGREV > FVGCBO > LRCTAG.

**Gauge gates (FVGREV only)** flag a confirm that would fire into trouble — they show an
**orange** triangle + tooltip and block the gauge *take*, but the alert still emits and
carries a `gated` flag (+ `gate_reason`) so Keryx can require approval. FVGCBO/LRCTAG bypass them (own gates).
- **Opp-zone** (`oppZoneGate`): fill within `oppZoneProximity` of a deep opposing zone (damage-aware via live edge; `oppZoneMinDepth`, `oppZoneMaxTags`).
- **LRC opp-band** (`revLrcOppGate`): fill near the opposing LRC σ-band — the lone validated entry win (`revLrcApproachDist` 100 / through 0).
- **Zone-distance** (`zoneDistGate`): confirm too far (`zoneDistMax`) from the nearest same-side zone.

**Exits** are shared by all three sources: fixed `tpPoints` TP, fixed `slPoints` SL, and
an optional **zone-anchored trailing SL** (`zoneExitSL`, validated +5.3% at penetration
`1.75` / min-height `45`). Source-specific stop overrides per the table above.

**Reading it:** the summary header (P&L since, win rate, exit-reason tally, peak-MFE
survival table) + the optional 20-worst-trades list. Each closed trade emits a
`>>> GAUGE CLOSE … src={FVGREV|FVGCBO|LRCTAG} …` log line (`logTradesOnly` for a clean
trade log), and the worst-20 rows tag EC (aqua) / CBO (fuchsia) / LRCTAG (blue).

## Inputs (Tunable)

Every input has an in-code tooltip; the meaningful knobs by group. **All point
inputs are MNQ-native** (the indicator is MNQ-only — no MES/ES auto-scaling):

| Group · Input | Default | Notes |
|---|---|---|
| **Detection** · `htfInput` | `60` (1H) | FVG detection source TF (`15`/`30`/`60`/`120`/`240`). Reversal TF = chart TF. |
| `minZoneSize` | `2.5` | Min zone height (MNQ pts). |
| `fvgFillPct` | `94` | Zone filled at this % penetration. |
| `revZoneEntry` | `-9.0` | Tag buffer — negative tags |N| pts OUTSIDE the boundary (near-miss wicks). Detector-definition knob. |
| `earlyConfirm` (+`ecMinDeg`/`ecRef45`/`ecSlopeBars`) | on | Seed the reversal tracker at zone birth if the 8-EMA slope is steep enough. Detector change. |
| `showCompBreakout` + `compMax*` / `cbMinZoneHeight` | on | FVGCBO trigger + compression/breakout caps. |
| **Trade Management** · `slPoints` / `tpPoints` | `130` / `435` | Fixed SL / TP (435 = full-window gauge optimum). |
| `zoneExitSL` (+`zoneExitBufferMult` `1.75` / `zoneSlMinHeight` `45`) | on | Zone-anchored trailing SL. |
| `cbUseSpecificStop` / `cbStopBuffer` | on / `5` | FVGCBO zone-boundary stop. |
| **Gates** (gauge) · `oppZoneGate` / `revLrcOppGate` / `zoneDistGate` | on | See [Gauge Trade Engine](#gauge-trade-engine). `revLrcApproachDist` `100`. |
| **LRCTAG (gauge)** · `lrcTradeEnable` / `lrcCrossClose` / `lrcStopMode` | on / `LRCTAG closes FVG*` / `Fixed` | LRCTAG trade source + cross-type close policy. |
| **Alerts** · `alertOnPending` / `includeGatedAlerts` / `use_csv_logging` | on / on / off | Pending TTS / send gated FVGREV / CSV backfill logging. |
| **Debug** · `enableLogging` / `logTradesOnly` | off | Verbose `>>>` logs / clean GAUGE CLOSE-only log. |
| **Display** · `showZoneList` / `showTradeVisuals` / `showWorstTrades` / `show5m/15mZones` | mixed | Visual toggles (no effect on detection). |

## Zone Lifecycle: Started → Forming → Formed

A zone moves through three states, surfaced in the status table:

- **Started at** (`formTime`) — when the gap *first* reached `minZoneSize` (the
  impulse displacement). This is a **first-seen latch**: set once, **persists
  through SHRANK** (gap dips below `minZoneSize` without price fully filling it —
  same zone wobbling), and resets only on a **full fill** (`close` trades back
  through the reference level) or a new HTF bar. So a gap flickering at the size
  threshold keeps one stable formation time, and a genuine fill-then-reform
  starts fresh.
- **Forming** — the gap exists but its defining bar hasn't closed yet (dashed
  preview box / "forming" row).
- **Formed at** (`detectTime`) — the HTF bar boundary where the 3-candle pattern
  completes and the zone commits; equivalently, the close of the impulse candle.

`zone_age_min` in the FVGREV payload = `confirm − formTime` (age from **Started
at**) — the maturity regressor for the backtest study.

**Why the latch matters (the bug it fixed):** the old code derived "forming
since" from an ephemeral per-tick variable that the gap flicker nulled, so the
table fell back to the *HTF bar open* (e.g. "10:00") even when the real impulse
was at 10:55. And a committed zone's `formTime` could inherit a **stale** value
via a TVID-collision lookup (grabbing an old same-TVID zone), producing absurd
ages (a 5-minute zone reading 13 days). Both fixed: the latch is stable through
flicker, and the formTime/detectTime lookup matches the entered zone by
**bounds**, not TVID.

## Chart-TF Modes: tracking (<1H) vs visual-only (≥1H)

The full pipeline runs only when the **chart TF is below the source TF** (e.g.
1m chart, 1H zones). At **chart TF ≥ 1H** (`timeframe.in_seconds() >= 3600`) the
indicator switches to **visual-only**:

| | < source TF (e.g. 1m) — canonical | ≥ 1H — visual-only |
|---|---|---|
| Zone boxes | ✅ | ✅ |
| Reversal tracking | ✅ | ❌ skipped |
| Alerts (FVGNEW/FILL/REV/pending) + CSV | ✅ | ❌ suppressed |
| Status table | ✅ detail | ❌ |
| Zone list table | ❌ | ✅ (`showZoneList`) |

**Why:** `f_htf_bar` aggregates HTF bars from chart bars, which requires the chart TF
to *divide* the source TF. At chart TF ≥ source TF there's no sub-structure to
aggregate (`isNewHtfBar` is always true), so tracking is skipped and the chart is a
visual aid only — the canonical alerting instance runs below the source TF.

**Zone list (≥1H):** merged demand+supply, newest-first by formed time, capped
at 20 rows, columns `TVID | Low–High | Formed`. **Forming rows** list first
(orange "forming") with a dashed preview box, so a zone appears up to an hour
before it would otherwise show on the 1H bar close. The forming gap is derived
**directly** from the developing bar (the pending-preview boxes don't exist when
chart TF == HTF TF, since `isNewHtfBar` is always true there).

The forming-row gap test mirrors `detect_bullish/detect_bearish` exactly — demand
`htfLow0 − htfHigh2 ≥ minZoneSize` (bounds `htfHigh2 – htfLow0`), supply
`htfLow2 − htfHigh0 ≥ minZoneSize` (bounds `htfHigh0 – htfLow2`) — and is
suppressed on the confirm tick (`barstate.isconfirmed`) so it hands off cleanly
to the committed row/box. (Earlier it used the bar[1] `htfHigh1/htfLow1`
reference, which on the 1H chart tracked a *different* gap than the one that
commits, causing a "committed but still says forming" mismatch.)

> ⚠️ **Verify next session:** confirm on a live 1H chart (not the 14:00
> maintenance window) that a forming row/box matches the zone that subsequently
> commits, with no lingering "forming" duplicate after commit.

## TVID collision: correlate by bounds

`generate_tvid_seeded(seed)` reduces the seed to **seconds-into-day**:
`tvid = 100000 + (seconds_of_day % 900000)`. The seed is `htfTime0` (HTF bar
open), so for 1H zones `tvid = 100000 + hour×3600` — **purely the hour of day**:

- Every 13:00 zone on every day is `146800`; the just-detected zone and the
  same-hour forming zone share it; it doesn't distinguish bull vs bear.
- A 3-week export had 66 zones but only 21 distinct TVIDs.

**The trade pipeline is robust to this** — the formTime/detectTime lookup matches
by zone **bounds**, not TVID, so trades and `zone_age_min` are correct. But the
TVID is **not a reliable correlation key**: to match a zone between the 1m and 1H
charts, use the **Low–High bounds** (unique, identical across charts). A proper
unique-TVID redesign is a separate task (touches the shared library + Keryx
parser/storage).

## Chart-State Divergence (historical)

The current design is **deterministic** — detection reads only CLOSED source bars
aggregated by `f_htf_bar`, with no `request.security_lower_tf` and no `lookahead_on`,
so historical recalc, bar-replay, and live produce byte-identical state. `backfill ==
live` at a fixed chart TF; the elaborate divergence this section once documented is
**gone**. Two things still matter:

**Chart reloads wipe `var` state.** Pine re-initializes every `var` / `RevState` on any
script restart (input change, refresh, tab reopen, TV recompile push). After a reload
the on-chart status table is rebuilt from scratch, so it can show "no alert ever
happened" for a trade that genuinely fired live — but the trade is **safe**: once
`alert()` ran on a real-time bar, the row is in `trade_alerts`. The table is run-local
cosmetics; the DB is truth. The `>>> SCRIPT RUN INIT` log (once per run, not gated by
`enableLogging`; grep `RUN INIT`) timestamps each restart for forensics.

**Why the redesign happened (pre-determinism).** The old path used
`request.security_lower_tf("1", …)` + `lookahead_on`, so historical re-eval saw the
*final* HTF bar extreme while live saw the *developing* one — a stricter historical
zone that missed "opening-wick" near-miss entries the live chart caught (~5/day on
MNQ). Those near-misses were **net losers** (corrected 1m backfill PF 1.90 vs live
1.15), so CSV backfill was *optimistically* biased. The deterministic rebuild
eliminated the asymmetry; this is kept only to explain old live↔backfill P&L gaps.

## Validation Status

### Zone maturity (`zone_age_min`) → no correlation, gate stays off

**Question:** does the zone's age at confirm (`zone_age_min` = confirm − `formTime`)
predict trade outcome? If older (or younger) zones won more, `minZoneMaturityMin`
could gate on it.

**Method:** backtest MNQ 2026-02-19→06-02 with the gate OFF (all 541 confirmed
FVGREV carrying `zone_age_min`), then bucket trade win-rate/PnL by age **within
direction** (demand vs supply) — because in a directional regime the early-age
taps skew one way, so age and direction must not be conflated.
(`plans/fvg-maturity-study.md`, run `141fbc9d`.)

**Result — no meaningful relationship.** Point-biserial r(win, age): demand
**+0.07**, supply **−0.09**, both |r| < 0.1. The tidy "fresh zones win" gradient
in the combined view (0-15min 67% WR → 120-240min 34%) is a **direction/regime
composition artifact** — it dissolves once split by direction. Old zones are not
worse: demand 240+min is among the best buckets (49% WR, PF 16), which actively
contradicts a *minimum*-maturity gate.

| age bin | demand n / WR% | supply n / WR% |
|---|---|---|
| 0-15 | 7 / 57 | 2 / 100 |
| 15-30 | 16 / 56 | 8 / 50 |
| 30-60 | 35 / 49 | 31 / 52 |
| 60-120 | 54 / 37 | 47 / 43 |
| 120-240 | 22 / 46 | 16 / 19 |
| 240+ | 45 / 49 | 32 / 31 |

**Verdict: NO-GO — no maturity gate.** (The `minZoneMaturityMin` input has since
been removed; `zone_age_min` is still emitted on the payload for ad-hoc analysis.)

> ⚠️ Data caveat (resolved): the first pass looked like the backtester was
> fabricating winners (133 trades "held" for months). That was a **`closed_at`
> timestamp bug** — backtest TP-exhaustion closes were stamped with wall-clock
> `now()` instead of the simulation close time (regression in commit `1bead8c6`,
> 2026-05-18; fixed 2026-06-02). The trades closed correctly at the right sim
> time; only the recorded `closed_at` was wrong, so P&L was always valid and
> unchanged after the fix. The table above is on corrected data.

### ✅ Validated

- **Cross-chart-TF determinism (1m vs 5m).** 60/62 (97%) pairwise-identical
  trades over 4/12-4/30 overlap window. Net $438 divergence on 4 trades is
  fill-timing noise within the same algorithm. (Run pre-dating the determinism
  rebuild; the native-chart-bar redesign makes the alert set identical by
  construction at a fixed chart TF, no longer just empirically.)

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

- **No hindsight bias.** Unlike the detector's `lowestIdx`-shift problem
  (where backfill replayed with the settled array but live evaluated against
  a partially-grown array), the state machine processes each chart bar exactly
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

`fvg.pine` keeps the state machine but runs it from any chart TF, and emits
FVGNEW / FVGFILL zone alerts too, so a single backfill session populates zones and
FVGREV in one upload. Its **first** cut fed the kernel via
`request.security_lower_tf("1", …)` (1m sub-bars) — empirically identical alert sets,
but with the lookahead asymmetry described in
[Chart-State Divergence](#chart-state-divergence-historical). The **current**
design replaced that with the native-chart-bar determinism rebuild: detection runs on
CLOSED chart bars with HTF zones aggregated by `f_htf_bar`, no sub-bar fetch and no
lookahead, so live == backfill *by construction* at a fixed chart TF.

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
