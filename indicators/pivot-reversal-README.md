# PB Pivot Reversal (`pivot-reversal.pine`)

A 1-minute **trade-alert** indicator that turns HTF pivot sweeps (HTFPVTSWP) into
confirmed counter-trend reversal alerts, using the shared FVGREV/LRCTAG reversal
kernel. It is the third sibling alongside `fvg.pine` (FVGREV) and
`linear-regression-channel.pine` (LRCTAG) — same mental model, same kernel, same
dual-fire pattern.

> Part of the HTFMR→Pine migration. Full design + history:
> `plans/htfmr-to-pine-reversal-mechanism.md` (§Phase 2).

---

## Why this is a separate indicator from `pivot-tracker.pine`

`pivot-tracker.pine` historically did two unrelated jobs: (1) draw structural
context (chart-TF pivots, weekly high/low, fib, pivot-anchored AVWAPs), and
(2) the M2-era HTF-sweep pool + HTFPVTSWP alert. Those two jobs want **different
chart timeframes**, and one indicator can't sit at both:

- **A trade-alert indicator must deploy on 1m.** The reversal kernel loop is
  gated by `barstate.isconfirmed`, so it runs at *chart-bar close*. On a 1m chart
  that's every minute — timely, one confirm per bar. On a 1H chart, a reversal
  that confirms at 10:05 wouldn't alert until 11:00, and multiple intra-hour
  confirms collapse into a single `freq_once_per_bar` fire. Unusable for live.
- **The structural visuals need a higher TF.** 4/4-lookback pivots, weekly
  tracking, fib, and AVWAP are noise on a 1m chart.

So the trade-alert half was **split out** into this indicator (deploys on 1m),
and `pivot-tracker.pine` stays on 1H/4H as pure structural visuals. This also
un-bolts the M2 coupling — each indicator now does one job on its natural TF.

### Note on the ~100K intrabar cap (and why it does *not* drive the split)

A common misconception: "deploy on 1m to get full history." Not so. TV caps
`request.security_lower_tf` at ~100K intrabars, and the chart-bar limit binds
regardless of chart TF:

| Deploy TF | Calendar span loaded | Reversal granularity |
|-----------|---------------------|----------------------|
| 1m        | ~2 weeks            | 1m (1 intrabar/bar)  |
| 5m        | ~2.5 months         | 1m (5 intrabars/bar) |
| 1H        | years (visuals), but only ~70 days of intrabars | 1m only for recent ~70d |

Backfill **depth** comes from the *backfill* chart TF, not from deploying live on
1m. The split is about **live alert fidelity** (above), not history depth.

---

## Deployment & backfill workflow

- **Live:** add to a **1m** chart of the instrument you trade. Heartbeat emits at
  TF "1".
- **CSV backfill:** turn on `Generate CSV for Backfill`, run on a **5m** chart
  (covers ~2.5 months, still 1m-granular via the LTF feed), download the Pine
  Logs, then run again on a **1m** chart to replace the most-recent window with
  precise 1m alerts and stitch. Same workflow as `fvg.pine`. "Good enough" for
  backtesting — not a perfect single-pass history.

---

## How it works

```
HTF pivots (request.security at Sweep TF, default 1H)
  └─ pooled (max 30), drawn as labels/lines, evicted oldest-first
1m feed (request.security_lower_tf '1': close/high/low/8-EMA/time)
  └─ per 1m sub-bar:
       ├─ BREACH: first 1m bar to reach an unswept HTF pivot
       │    ├─ fire RAW HTFPVTSWP alert (dual-fire; context/TTS)   ── once per pivot
       │    └─ ARM a reversal episode around the swept price       ── once per direction
       └─ KERNEL (shared PBUtilsLib RevState, EMA-2/2):
            tag = swept price (near edge) → tracking starts immediately
            far edge = swept price ∓ Invalidation Distance → INVALIDATION only
            EMA-2/2 reclaim + close beyond setupLevel → CONFIRM
              └─ fire CONFIRMED HTFPVTSWP|…|rev alert (the only one that trades)
```

- **Direction:** `bullish` = pivot **LOW** swept (liquidity grab below → long);
  `bearish` = pivot **HIGH** swept (→ short).
- **No slope filter.** Unlike LRCTAG, HTFPVTSWP carries a direction, not a band
  side, so there is no slope-with-trend gate.
- **Semantics = pure FVGREV** (not the old Keryx HTFMR deep-test): the sweep
  *enters tracking immediately*; the far edge is an *invalidation boundary only*
  ("price ran too far, too late — abandon"); EMA-2/2 does the confirming.
- **One setup per episode per direction.** A new sweep won't arm a second
  same-direction episode while one is still live (armed/tracking or in post-
  confirm MFE watch). The raw HTFPVTSWP still fires for every pivot breach.
- **Re-anchor while pending.** A rally sweeps pivot highs in ascending order; a
  fresh higher sweep while the short is still *pending* (pre-confirm) re-anchors
  the episode to the newer pivot — so the pending short rides up and confirms off
  the most recent swept high, not the first/lowest. Once *confirmed*, it's locked.
- **Freshness guard (born-swept).** `ta.pivothigh/low` confirms `sweepRightLen`
  bars *after* the high/low forms, so in a fast move a pivot can enter the pool
  already far past current price. Such a pivot (already breached at creation) is
  marked swept at birth — no raw sweep, no arm, drawn 🧹-styled. Only pivots price
  rises/falls to meet *after* they enter the pool count as fresh sweeps. Prevents
  arming a reversal off a stale level price left behind hours ago.
- **Measured re-entry (§9b).** A pivot is normally single-shot, but after a fired
  episode *closes* its swept level stays under watch for `Re-entry window (bars)`.
  The watch tracks the **overshoot** (peak distance price ran past the pivot) and
  re-arms the SAME level when price **reclaims** back through it *and* the reclaim
  travels at least the overshoot past the pivot (a measured failed re-test:
  `pivot − low ≥ overshoot` for a short). The overshoot freezes once price drops
  back through, so a continued breakout can't satisfy it — the watch just expires.
  On re-arm the reclaim criterion is **pre-latched**, but a *fresh* structure break
  still gates the re-fire, so it re-shorts only when structure breaks down again.
  Bounded by `Max re-entries per pivot` (default 1); the counter resets on any
  brand-new sweep. Re-anchoring (above) supersedes a *pending* episode with a
  newer pivot; re-entry instead revives a *closed* episode on the same pivot. The
  ARM log tags these `[re-entry N, reclaim pre-latched]`. Toggle: **Re-arm after
  stop (measured re-entry)**, default on.

---

## Alerts (dual-fire)

Both reuse `source = HTFPVTSWP`; a confirmed reversal is distinguished by the
`rev` field (so the Keryx parser tells them apart without a new source string).

**Raw sweep** (fires the instant a 1m bar breaches an HTF pivot):

```
HTFPVTSWP|<tvid>|<ticker>|<dir>|<sweptPrice>|<htfLabel>
```

**Confirmed reversal** (fires on EMA-2/2 confirm — the trade-opening alert):

```
HTFPVTSWP|<tvid>|<ticker>|<dir>|<entry>|rev|<extreme>|<nearEdge>|<farEdge>|<confirmTs>|<sweptPrice>|<htfLabel>|<chartTf>|<runStartIso>
```

- `dir` = `bullish` (long) | `bearish` (short)
- `entry` = confirm-bar close; `extreme` = tracked extreme (stop-reference)
- `nearEdge` = swept pivot price; `farEdge` = invalidation edge
  → **Keryx resolves SL = farEdge ∓ sl_pad** (sl_pad stays a Keryx exit setting)
- `rev` = literal discriminator vs the raw tag
- `sweptPrice` = the HTF pivot price (audit/UI)
- `htfLabel` = sweep TF ("1H"/"4H"); `chartTf` = `timeframe.period` (raw, e.g. "1")

This mirrors the LRCTAG `rev` payload (`plans/…` §6.3), differing only by
replacing LRCTAG's `(slopeDir, side)` with a single `sweptPrice` field. **The
Keryx-side parser branch for the confirmed shape is Phase 3 (backend) — not yet
wired.**

---

## On-chart visuals

- **Outcome markers** (always on — no toggle) — one evolving triangle per
  reversal episode, born at the sweep/arm, restyled in place as it resolves. This
  is the PVT identity (triangles), the analog of LRC's σ/Σ. The `Show trade lines
  and chips` toggle governs only the simulated-trade lines + P&L chips, never
  these glyphs:

  | State | Glyph | Color |
  |---|---|---|
  | Triggered (armed, pre-confirm) | hollow `△`/`▽` | dim direction color |
  | Confirmed trade alert | filled `▲`/`▼` | bright direction color |
  | Invalidated **before** confirm | hollow `△`/`▽` | light blue |
  | Confirmed then invalidated, MFE never hit (a **dud**) | filled `▲`/`▼` | orange |
  | Confirmed, MFE ≥ threshold ("worked") | filled `▲`/`▼` | stays bright |

  Position encodes direction: up glyph **below** the bar = long; down glyph
  **above** the bar = short. MFE threshold = `Outcome MFE Threshold` input
  (MES-base, ×2.5 for NQ). After a confirm the indicator keeps watching price to
  detect MFE-hit vs far-edge invalidation (this is indicator-side; the kernel
  resets after confirm).

- **Raw sweep markers** (`Show Raw Sweep Markers`) — a small `▲`/`▼` at every
  pivot-breach bar (marks the raw sweep). Subordinate to the outcome glyphs;
  toggle off if cluttered.

- **HTF pivot labels/lines** — each pooled HTF pivot, prefixed with 🧹 once swept.

- **Status table** (bottom-left) — trigger (pivot sweep @ price), swept-at time,
  invalidation level, alert status (`PENDING`/`ACTIVE`/`Idle`), TVID, confirm
  time, entry/extreme. Liveness reads the **episode** (`OmPhase`), so it returns
  to `Idle` once a setup resolves.

- **Invalidation line** — yellow far-edge line while a setup is live, episode-
  gated and anchor-clamped (so it never trips `line.new`'s bar-index distance cap
  on a deep 1m chart).

---

## Key inputs

| Group | Input | Default | Notes |
|---|---|---|---|
| Source | Sweep Pivot Timeframe | `60` (1H) | HTF the swept pivots come from |
| Source | Sweep Pivot Lookback / Lookahead | 6 / 6 | pivot confirmation window |
| Reversal | Invalidation Distance (MES base pts) | 20 | far edge offset; ×2.5 for NQ (→50) |
| Reversal | Confirm Sides | `both` | `bullish` / `bearish` / `both` |
| Reversal | Outcome MFE Threshold (MES base pts) | 20 | dud cutoff; ×2.5 for NQ |
| Reversal | Debug Logging | off | per-transition `log.info` |
| Sweep | Fire HTFPVTSWP webhook on sweep | on | the raw alert |
| Sweep | Generate CSV for Backfill | off | log raw + confirmed in CSV format |

Geometry (Invalidation Distance) now tunes on the slow loop: edit input →
re-backfill → re-run. **TP/SL stay Keryx exit settings** (freely sweepable).

---

## Relationship to `pivot-tracker.pine` & backend

- `pivot-tracker.pine` keeps the structural visuals on 1H/4H but was stripped of
  the HTFPVTSWP webhook + heartbeat so they don't double-fire — it is now
  **alert-less** (feeds Keryx no data). It *keeps* the sweep-detection + ▲/▼
  triangle markers purely as a higher-TF visual heads-up.
- **Heartbeat** `PB_PIVOT_REVERSAL` comes from *this* indicator at TF "1". The
  registry (`apps/api/constants/indicators.py`) tracks `PB_PIVOT_REVERSAL`
  (ticker MNQ, expected_tf "1") and the health widget maps it to filename
  `pivot-reversal`; the old `PB_PIVOT_TRACKER` entry is gone.
- **Library:** imports `PBUtilsLib/79` (the shared kernel). The small visual
  helpers (`f_del_line` etc.) are local copies of the LRC pattern; folding them
  into utils is deferred to a later library bump.

---

## Status

- **Built 2026-06-01, NOT yet TV-validated.** Author cannot compile Pine; validate
  by reloading on a 1m chart and checking the Pine Logs + status table + markers.
- Deploy in **isolation** while testing (don't run alongside the un-stripped
  `pivot-tracker.pine`, or HTFPVTSWP will fire from both).
- Commits with Phases 0–2 (FVG kernel extract + LRC + this) after all three
  validate in TradingView.
