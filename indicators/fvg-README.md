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
the file. It imports only `paddyinpdx/PBUtilsLib/50` for general utilities.

| Component | Location |
|---|---|
| `FvgZone` UDT, `detect_bullish` / `detect_bearish` | inline |
| Penetration tracking + fill check (`zone.update`) | inline |
| Entry threshold formula (`zone.entry_threshold`) | inline |
| `RevState` bar-by-bar state machine (`try_enter_bull` / `try_enter_bear`, `update_tracking`, `commit_alert`) — parallel per-direction trackers since `f3911549` | inline |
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

All payloads end with `|{chart_tf}|{run_started_at}`. `chart_tf` distinguishes
live (1m) vs backfill (5m) origin downstream; `run_started_at` is the
wall-clock timestamp of the script run that fired the alert, used for
chart-state forensics (see [Chart-State Divergence](#chart-state-divergence-lookahead-bias-and-script-reloads)).

### FVGNEW (zone created)

```
FVGNEW|{zone_tvid}|{ticker}|{direction}|{zone_high}|{zone_low}|{source_tf}|{chart_tf}|{run_started_at}
```

For supply (`direction=supply`), `zone_high` is the top of the zone (= low of
the bar 2 ago) and `zone_low` is the bottom (= high of the impulse-down bar).
For demand (`direction=demand`), `zone_high` is the top of the impulse-up bar
gap (= low of the current bar) and `zone_low` is the bottom (= high of the
bar 2 ago).

### FVGFILL (zone closed by penetration)

```
FVGFILL|{zone_tvid}|{ticker}|{direction}|{zone_high}|{zone_low}|{source_tf}|{chart_tf}|{run_started_at}
```

Same field order as FVGNEW. Fires when penetration crosses `fvgFillPct` of
zone height.

### FVGREV (trade alert)

```
FVGREV|{alert_tvid}|{ticker}|{direction}|{entry_price}|{reason}|{extreme}|{zone_low}|{zone_high}|{confirm_time}|{zone_tvid}|{source_tf}|final|{chart_tf}|{zone_age_min}|{run_started_at}
```

| Field | Description |
|---|---|
| `alert_tvid` | 6-digit ID from `generate_tvid()` at the chart bar's `time`. Minute-precise on 1m, hour-precise on 1H. **Not globally unique** — see [TVID collision](#tvid-collision-correlate-by-bounds). |
| `entry_price` | Setup candle's high (long) or low (short) |
| `reason` | Literal `"Demand zone reversal"` or `"Supply zone reversal"` |
| `extreme` | Deepest price reached in the zone before reversal |
| `confirm_time` | HH:MM PT when the 1m reversal confirmed (sub-bar precision, independent of chart TF) |
| `zone_tvid` | Links to the FVGNEW zone (hour-of-day id — **not unique**, correlate by bounds) |
| `source_tf` | Source TF label (`15m`, `30m`, `1H`, `4H`) — selected via `htfInput` |
| `final` | Literal — every commit is final (state machine fires once per detection) |
| `chart_tf` | Chart resolution the indicator was running on (`1m`, `5m`, `15m`, `1H`, ...) |
| `zone_age_min` | **Zone age at confirm, in minutes** = `confirm − formTime` (the gap's first-seen/"Started at" time). `-1` if formTime couldn't be resolved. Lets backtests bucket trade outcome by how mature the zone was when it fired. See [Zone Lifecycle](#zone-lifecycle-started--forming--formed). |
| `run_started_at` | ISO PT timestamp of the moment the firing script run reached the latest bar. Lets you cluster alerts by run and detect reload-related state divergence. Always the **last** field. |

The backend parser (`apps/api/services/alerts/_parser.py`) extracts `chart_tf`
**and `zone_age_min`** into alert metadata (`metadata.chart_tf`,
`metadata.zone_age_min`); older payloads (no `zone_age_min`, `run_started_at` at
that position) are skipped gracefully via an `int()` guard. `run_started_at`
is kept only in the raw payload (queryable via `trade_alerts.tv_alert_message`).

### Pending Alerts (TTS Heads-Up)

When a 2/2-above-EMA (long) or 2/2-below-EMA (short) **SETUP** establishes —
i.e., `setupLevel` is locked in and price is now poised to confirm — a
free-form text alert fires for TTS announcement only (not stored in
`trade_alerts`):

```
Pending {ticker} FVGREV {long|short}, confirms {above|below} {setupLevel} from {source_tf} {demand|supply} zone.
```

Restricted to 0530–1300 PT (RTH-aligned). Used as a heads-up to monitor for
confirmation; no trading decision is made on Pending. Re-fires on every fresh
setup within a tracking session when `pendingAlertPerSetup` is on (default);
once per tracking session when off. Suppressed when the zone has hit
`maxAttemptsPerZonePerDay`.

(History: pending alerts originally fired on `try_enter` zone entry. Moved to
the 2/2-EMA setup boundary in commit `8c3378b1` because zone-entry alerts had
too many false positives — price would tag a zone, briefly pause, and snap
back without forming a setup.)

## Suppression Gates

Each commit must pass three gates before firing FVGREV. All state resets at
midnight PT.

| Gate | Description |
|---|---|
| **Direction lock** (opt-in) | When `enableDirectionLock` is ON, one direction per calendar day: a long blocks subsequent shorts and vice versa. **Default OFF** as of commit `97b3cebe` — backtest 2026-01-20→2026-04-30 on MNQ showed lock-off netted +$811 / +202 pts vs lock-on with comparable WR and identical drawdown. |
| **Max attempts per zone per day** | A zone can fire at most `maxAttemptsPerZonePerDay` times (default 2). Validated empirically: attempt 1 PF 4.18, attempt 2 PF 2.51, attempt 3 PF 1.51 — cap=2 captures all real value while killing low-quality 3rd+ retries. |
| **Opposing zone proximity** | If entry price is within `revOppZoneBuffer` points of an unfilled opposing FVG zone, suppress. Default `0` (disabled). |
| **Zone maturity** (opt-in) | When `minZoneMaturityMin > 0`, a confirm is **HELD** (not sent) until the zone is at least that many minutes old, measured from its first-seen formation (`formTime`), not the hour-open detection. Unlike the other gates this is **"not yet", not "never"**: it calls `reset_confirm()` only (never `reset_tracking()`), so the zone keeps tracking and the **first re-confirm at/after the threshold fires normally**. Default `0` (off). **Study verdict (2026-06-02): NO-GO — leave at 0.** No zone-age→win-rate correlation within direction (see [Zone-maturity study](#zone-maturity-zone_age_min--no-correlation-gate-stays-off)). |

**Extreme-breach behavior** differs from the legacy detector. When `enableDirectionLock`
is ON, extreme breach resets `todayDirection` (allowing the opposite
direction to fire again). The per-zone count in `alertedZones` is NOT cleared
by breach — `maxAttemptsPerZonePerDay` remains a hard cap. The state
machine's natural ordering plus the cap was empirically cleaner than the
detector's reset-on-breach logic, which had implicit dependence on the
shifting `lowestIdx` anchor.

## Inputs (Tunable)

| Input | Default | Notes |
|---|---|---|
| `htfInput` | `60` (1H) | Source TF for FVG zone detection (`15`/`30`/`60`/`240`) |
| `fvgFillPct` | `95` | Zone considered filled at this % penetration. (Tooltip notes 100 outperformed 90 on the validation window; current default of 95 is a slight back-off from 100 for conservatism — see Validation Status.) |
| `minZoneSize` | `3.0` × `pointScale` (= 7.5 on NQ/MNQ) | Minimum zone height (in MES base pts) to track. Auto-scaled 2.5× for NQ/MNQ. |
| `revZoneEntry` | **hardcoded `-1.0` (not an input)** | 1pt tolerance OUTSIDE the zone boundary still counts as a tag. Hardcoded for MNQ as of commit `97b3cebe` — wicks within 1 pt of the boundary were previously ignored, causing near-miss frustrations. Negative value flips the threshold check so demand triggers at high+1 and supply at low-1. |
| `revOppZoneBuffer` | `0.0` (disabled) | Suppress entries within N base pts of an opposing unfilled FVG zone. Scaled by `pointScale`. |
| `maxAttemptsPerZonePerDay` | `2` | Hard cap on FVGREV alerts per (zone, day). 0 = unlimited (legacy). 1 = no re-entries. |
| `enableDirectionLock` | `false` | When ON: once a long fires, no further longs can fire today until price breaches that alert's extreme low (and vice versa). Default OFF per validation backtest. |
| `minZoneMaturityMin` | `0` (off) | Min zone age (minutes, from `formTime`) before a confirm may fire. Confirms before this are held, not killed — the first re-confirm once mature fires. **Maturity study done (2026-06-02): no age→outcome signal — keep at 0.** See [Validation Status](#zone-maturity-zone_age_min--no-correlation-gate-stays-off). |
| `showZoneList` | `true` | On 1H+ charts (visual-only mode), show the compact zone list (TVID + Low–High + Formed) in the corner table for cross-referencing zones on the 1m chart. No effect below 1H. |
| `alertOnPending` | `true` | Fire a "Pending FVGREV" TTS heads-up at the 2/2-EMA setup boundary. |
| `pendingAlertPerSetup` | `true` | When ON, every fresh 2/2-EMA setup re-fires the pending alert. When OFF, fires once per tracking session. |
| `enableLogging` | `false` | Verbose debug logging — emits `>>> EVENT`, `>>> CONFIRM_GATE`, `>>> COMMIT_ALERT`, `>>> ENTRY MISS`, etc. to Pine Logs. Use for forensics; toggling causes a script reload. |
| `use_csv_logging` | `false` | Emit FVGREV/FVGNEW/FVGFILL alerts to Pine Logs in CSV-friendly format for backfill upload. |
| `show5mZones` / `show15mZones` | `false` | Render 5m / 15m FVG zone overlays for visual context. Not used for trade detection. |
| `showFilledZones` / `filledZoneDays` | `false`, `5` | Retain filled zone boxes (restyled, frozen at fill bar) for N trading days. Visual only. |

**Note on `enableLogging` vs `use_csv_logging`**: as of the current code,
both can be on simultaneously. CSV log lines have no `>>>` prefix; debug log
lines do. Filter Pine Logs by prefix to separate them.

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

| | < 1H (e.g. 1m) — canonical | ≥ 1H — visual-only |
|---|---|---|
| Zone boxes | ✅ | ✅ |
| 1m reversal tracking | ✅ | ❌ skipped |
| Alerts (FVGNEW/FILL/REV/pending) + CSV | ✅ | ❌ suppressed |
| Status table | ✅ detail (active/pending/suppressed) | ❌ |
| Zone list table | ❌ | ✅ (`showZoneList`) |

**Why:** the tracking's time references (`request.security_lower_tf` 1m +
same-TF HTF reads) are unreliable at ≥1H (zones dated to 2023). The **canonical
alerting instance is the 1m chart**; the 1H chart is a visual aid only.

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

## Chart-State Divergence (Lookahead Bias and Script Reloads)

This is a non-obvious gotcha that affects how `fvg.pine` behaves across
different chart instances and across script-restart boundaries. It is **not a
bug** — it's a structural consequence of `request.security(..., lookahead=barmerge.lookahead_on)`
combined with Pine's per-run state model. Understand this before reconciling
the on-chart status table against the CSV backfill or the DB.

### The asymmetry

HTF zone detection at `fvg.pine:390-391` uses `lookahead=barmerge.lookahead_on`.
The flag returns different values depending on whether the script is
evaluating the bar in real-time or historical mode:

| Bar state at the moment script processes the 18:00 1m sub-bar | What `htfHigh0` returns | Effect on supply `zone.low` |
|---|---|---|
| Real-time (live chart running through 18:00, or Bar Replay playing through 18:00 with that bar still "current") | Developing 1H bar's **running** high — just the 18:00 1m's high so far | Lower (e.g., `30262.25`) → more permissive entry threshold |
| Historical (chart loaded after the 1H bar already closed, or replay past the bar) | The **final** 1H high — the whole 1H bar is complete | Higher (e.g., `30263.5`) → stricter entry threshold |

Both behaviors are "correct" for their context. The trade-off in the
indicator's design is documented at `fvg.pine:386-388`: lookahead is used so
that a live monitor recognizes the zone the instant the new HTF bar opens
(rather than waiting up to 59 minutes for the HTF to close). The cost is
that historical re-evaluation sees future HTF data the live chart didn't.

### Practical consequence #1: 1m chart CSV backfills systematically under-count

A 1m-chart CSV backfill generated *after* the trading day will miss every
"opening-minute wick" near-miss entry that a live 1m chart would have
captured. Concretely: if the very first 1m of an HTF bar wicks within ~1 pt
of an opposing FVG zone and then pulls back (rather than continuing higher
and re-stamping the 1H high), the live chart's `zone.low` was set permissively
and the wick tagged; the historical re-eval's `zone.low` is stricter and the
wick misses by a fraction of a point.

Concrete example from 2026-05-28: 18:00 1m had `bHigh=30262.25`. Live
detection put `zone.low=30262.25` (threshold `30261.25` with `revZoneEntry=-1.0`)
— wick tags, tracking starts, 18:03 CONFIRM, alert fires. Historical
re-detection put `zone.low=30263.5` (final 1H high; threshold `30262.5`) —
wick misses by `0.25`, no tracking, no 18:03 alert.

Frequency (measured 2026-06, May 12→Jun 4 window): **~5–10 affected
alerts/day** on MNQ — **101 live-only FVGREV over ~20 sessions** (≈5/day
average, peaks ~13). Far higher than the original 0–5 guess, and — once the
bar-open timestamp bug is fixed — the **dominant** remaining live↔backfill
divergence (it leaves corrected 1m backfill still ~3.6× live P&L). Tell: a
large share have `extreme` landing *exactly* on the zone boundary — the wick
just kissed the permissive developing-1H edge that the strict final-1H recalc
shifts away.

**Direction of bias — the earlier "real edge" reading was BACKWARDS.** These
near-misses are **net losers** in aggregate: corrected 1m backfill (which
*omits* them) ran **PF 1.90** vs live **PF 1.15** (which *trades* them) over
the clean window. So CSV-backfill is **optimistically biased** — it "wins"
partly because it never trades these shallow-tag reversals that mostly fail.
(The −130 loser on 06-04 00:05 was one of these live-only near-misses.)

**Mitigation**: prefer DB-replay / `alert_origin=live` backtests over
CSV-backfill for fidelity-critical work. CSV-backfill alert *count* is a lower
bound; its *P&L* is an **upper** bound (optimistic).

### Practical consequence #2: chart reloads wipe `var` state

Pine's `var` arrays and `RevState` fields are re-initialized on every
script restart. Reloads happen on: input changes (including toggling
`enableLogging`), browser refresh, chart tab close/reopen, TradingView's
own server-side script recompile pushes.

After a reload, historical re-evaluation rebuilds zones with the strict
(final-lookahead) bounds. Any near-miss tracker that was alive from a live
session is gone. The status table then shows "no alert ever happened" for a
trade that genuinely fired live and is in the DB.

The trade itself is safe — once `alert()` ran on a real-time bar and the
webhook received, the row is in `trade_alerts`. But the chart's visual
state will look like it forgot.

### Practical consequence #3: same chart, different runs, different outputs

If you generate a CSV from Pine Logs at time T1 (with the chart in one
run), then enter Bar Replay (forcing a script restart) and screenshot the
status table at T2, the two artifacts can show different state for the
same bar — because they came from two different runs with different
lookahead regimes. This was the source of the entire 2026-05-28 18:03
investigation. The table showed an `Alert TVID 064980` commit at 18:03
that did not exist in the CSV log; both were correct for their respective
runs.

### Diagnostics

Two complementary mechanisms are wired into `fvg.pine` to surface
run-boundary forensics:

1. **`>>> SCRIPT RUN INIT` log line** (`fvg.pine` RUN-START CAPTURE block) —
   emits once per script run on first reach of `barstate.islast`. Includes
   `runStartedAt` (wall-clock at run start), `latestBarTime` (the bar the
   script caught up to), and a dump of every resolved input. Intentionally
   NOT gated by `enableLogging`, because enabling that input would itself
   trigger the reload we're trying to detect. Grep Pine Logs for
   `RUN INIT` to see every restart with timestamps.

2. **`run_started_at` field in every alert payload** — appended as the last
   pipe-fragment of FVGNEW / FVGFILL / FVGREV. Stored verbatim in
   `trade_alerts.tv_alert_message`. Query examples:

   ```sql
   -- Cluster alerts by firing run:
   SELECT alert_tvid, created_at,
          split_part(tv_alert_message, '|', N) AS run_started_at
   FROM trade_alerts WHERE source='FVGREV' ORDER BY created_at;
   ```
   (Adjust `N` to the payload's run_started_at position.) Suspicious gaps
   in delivery followed by `run_started_at` jumping forward indicate the
   chart reloaded during the gap.

### Mental model for reconciling discrepancies

When the status table and a CSV / DB row disagree, walk through this checklist:

1. **What chart TF fired the DB alert?** Check `metadata->>'chart_tf'`. A
   1H chart can't fire opening-wick alerts; a 1m chart can.
2. **What run produced the table state?** Check the most recent
   `>>> SCRIPT RUN INIT` log line. If it's recent, the table is from a
   fresh run that may have re-detected zones with strict (final-lookahead)
   bounds.
3. **What run produced the alert?** Check the alert payload's
   `run_started_at` field. If different from the current run, the alert
   came from a different chart instance or a prior run.
4. **Are there `>>> ENTRY MISS` lines near the missing alert's time?** A
   near-miss within ~1 MNQ pt tells you the historical re-eval saw a
   stricter zone and the wick fell just short.

If steps 1-4 all check out and the alert still appears in the table without
a matching COMMIT_ALERT log line in the same run, then you have a real
bug. Until then, suspect chart-state divergence first.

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

**Verdict: NO-GO on `minZoneMaturityMin` — leave at 0 (dormant, harmless).**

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
