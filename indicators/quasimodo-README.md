# PB Quasimodo (QM) — Reading & Tuning Guide

Companion notes for `quasimodo.pine`. QM ("over-and-under") is a failed-breakout
reversal built on three confirmed swing pivots. It is a **companion/heads-up
source only** (TTS + push; it never opens a Keryx trade); the on-chart gauge is a
research surface, not a backtest.

## The pattern

Two directional mirrors:

- **QM Short** (a top): left-shoulder high **H1** → base low **L1** → a **higher
  high H2** (the *head*) → then a break **down** through L1. Price went *over* the
  prior high, then *under* the prior low.
- **QM Long** (a bottom): mirror — LS low **L1** → base high **H1** → a **lower low
  L2** (head) → break **up** through H1.

The thesis: the **head** is a liquidity grab that traps breakout traders; the
break-of-structure confirms the order-flow flip; the **left shoulder** is the
unmitigated origin you fade back to.

## The two types (over-and-under)

Time runs left→right; price is vertical.

### QM SHORT — a top ("over the high, then under the low")
```
 price
   ▲                         ● H2        HEAD = KILL LINE (pre-fire): a wick
   │                        /    \       ABOVE H2 invalidates — no failed
   │      ● H1             /      \       breakout, so it's not a reversal.
   │     /   \            /        \                    ╱╲   ⓡ RETRACE entry:
   ├────/─────\──────────/──────────\──────────────────╱──●  price rallies back
   │   /       \        /            \         reject ← ▼      to the H1 level
   │  /         \      /              \                  ╲     and rejects → SHORT
   │             \    /                \                  ╲↓
   ├──────────────●──────────────────────╲────────────────  L1 / BASE level  (= BOS line)
   │             L1                        ╲
   │                                 ⓑ      ╲   ⓑ BREAK entry: first close
   │                               BREAK      ╲    BELOW L1 by the per-TF BOS
   │                                           ╲   depth → SHORT
   │                                            ▼  runaway down
   └──────────────────────────────────────────────────────▶ time
   H1 = Left Shoulder = retrace entry / origin — NOT a kill line (price is *meant*
   to return here). Setup also expires if no entry fires within the Setup Window
   (~60 bars). Once fired, the trade is on its stop, not these levels.
```

### QM LONG — a bottom (mirror: "under the low, then over the high")
```
 price
   ▲                                                ↑ runaway up
   │      ● H1                                ⓑ    /    ⓑ BREAK entry: first close
   ├─────/───\───────────────────────────────────/────  H1 / BASE level  (= BOS line)
   │    /     \                                  /
   │   /       \                    ╱╲          /
   ├──●─────────\──────────────────╱──╲────────●──────  L1 / Left-Shoulder level
   │ L1          \        hold → ↑ ╱    ▼  (ⓡ RETRACE entry: price dips back
   │              \              ╱      ╲     to L1 and holds → LONG)
   │               \            ╱        ╲↑ long
   │                \          ╱
   │                 ● L2 ────╱   HEAD = KILL LINE (pre-fire): a wick BELOW L2
   │                (head)        invalidates. L2 = a LOWER low than L1, the grab.
   └──────────────────────────────────────────────────▶ time
   L1 = Left Shoulder = retrace entry / origin — NOT a kill line (price is *meant*
   to return here). Setup also expires if no entry fires within the Setup Window
   (~60 bars). Once fired, the trade is on its stop, not these levels.
```

## Entry modes (`Entry Mode`)

**Only Retrace is technically a Quasimodo.** QM is the *structure*; the QM's edge
is the trap closing at the lower high (fading the retrace to the origin). Break
reuses the QM arm but enters on the structural break itself — a different trade
archetype.

- **`ⓡ` Retrace — the QM entry.** Waits for the pullback to the **Left-Shoulder
  level** (the origin) and fades it; the lower high is where the trap closes — the
  textbook over-and-under. Better R:R when price returns; **misses runaways
  entirely** (its limit sits at the origin for a move that never comes back).
- **`ⓑ` Break — a break-of-structure / failed-breakout *momentum* entry.** Fires
  the instant price closes through the **base** by the per-TF BOS depth — i.e. on
  the CHoCH that confirms the higher high was a failed breakout, *before* (and
  without requiring) the lower high. It's QM-*shaped* (still needs the full LS →
  base → higher-high arm) but it's a continuation-of-the-new-direction trade, not
  the QM reversal fade. Catches **runaways** (moves that break and never pull back);
  cost: worse entry, wider stop.
- **Either** (default) — whichever triggers first; one fire per setup.

**Break and Retrace are two different edges, not two flavors of one trade** —
momentum-continuation vs. reversal-fade — sharing one detector and one "QM" label
(the payload discloses which via `trigger`, and the on-chart label appends
" · break" / " · retrace"). That's why **Break tends to show ~2× the gauge P&L**:
it captures the fat tail of the breakdown leg, which the reversal fade structurally
can't touch. So their P&L isn't "which QM setting is better" — it's apples
(momentum) vs. oranges (reversal). Caveat: Break's edge comes with a **lower win
rate, wider stops, and worse per-trade drawdown** — read win-rate + worst-trades,
not just the P&L headline, and remember the gauge is a single-slot flip sim (the 2×
is directional, not validated).

**Invalidation (armed setup, pre-fire only):**

- **Head reclaim** — a confirmed bar whose **wick** breaches the head (`high > head`
  for a short, `low < head` for a long) kills it: exceeding the grab extreme means
  there was no failed breakout, so it's not a reversal. *Wick, not close.*
- **Window expiry** — no entry triggers within the **Setup Window** (~60 bars from
  the arm).

It is **not** the left shoulder — the shoulder is the retrace *entry* zone (price is
meant to rally back to it), so a move past the shoulder *but below the head* is
expected, not invalidation. Level hierarchy (short, top → bottom):

| Level | Short condition | Role |
|---|---|---|
| **Head** (H2) | `high > head` (wick) | **kill line** (pre-fire) |
| Left shoulder (H1) | rally back to it | retrace **entry** / origin |
| Base (L1) | close below by BOS depth | break **trigger** |
| — | 60 bars from arm | window timeout |

Once the QM **fires**, none of this applies — the trade is managed by its stop
(gauge: fixed 130 pt; discretionary: just above the entry's swing high), not the
pattern.

## What QM draws on the chart

On a confirmed fire (with *Draw the over-and-under structure* on), QM paints a
skeleton in the signal color — **red = short, green = long**:

- **Two solid lines** connecting **LS → base → head** (the zig-zag).
- **One dashed horizontal line** = the **left-shoulder level extended right to the
  entry bar** — the **QM level / retrace target** and the origin you're fading.

### Labels
- **Chart-native** (your chart's TF): `QM` (normal) or `QM↟` / `QM↡` (deep).
  Shorts sit **above** the bar, longs **below**.
  - **`↟` / `↡` = the "deep" grade**, not direction. Graded *deep* when the head
    extension exceeds **Deep-QM Head Extension** (default **2.0 × ATR**). The arrow
    points the way the head spiked: short head up (`↟`), long head down (`↡`). Plain
    `QM` = normal grade. Grade label only — it does **not** gate detection. **Treat
    it as cosmetic:** it measures the *upside* head leg, not the downside liquidity
    grab, and a log study found head-extension a red herring (see "What's been
    tested" below).
  - **`◆` (orange, by the QM label) = volume-confirmed grab.** Marks a QM whose
    break-of-structure bar cleared the volume spike — the *substantive* quality cue
    (vs. the cosmetic depth arrow). Toggle with *Mark volume-confirmed grabs*; see
    "What's been tested".
- **HTF**: `QM S 5m`, `QM L 15m`, `QM S 1H`, etc. — the same detection run on a
  higher TF via `request.security`, printed on the bar where that HTF bar closed.
  **Heads-up only — HTF signals are not gauged/traded.** Each TF shows only on a
  chart *finer* than it (e.g. 5m QMs render on a 1m chart, not on a 5m chart where
  5m is chart-native).

### Not QM (if you see them, they're other indicators)
QM never prints `CHoCH` / `BOS` text, and it draws no horizontal S/R bands. Those
come from other indicators on the chart (e.g. `pivot-reversal.pine`'s
market-structure visuals; a levels indicator).

### Chart timeframe — sub-5m is HTF-viewing only
On a **sub-5m chart (1m/2m/3m/4m)** chart-native QM detection is **disabled**
(`nativeQmOk = chartSec >= 300`) — 1m-grade swing structure is noise — so no native
labels/alerts/gauge fire. Only the **HTF QMs (5m and up)** are shown, and a red
bottom-center banner says so (*"Only QM alerts from TF ≥ 5m are shown"*). Use the 1m
chart purely to *view / time* the 5m+ QMs. On a **5m+ chart** chart-native detection
runs normally (and is gauged); 5m is chart-native there, so the 5m HTF label is
suppressed to avoid duplication.

## Stops, grading & what's been tested

- **Stop placement.** The canonical QM stop sits **just above the lower high** (the
  right shoulder / entry) — structural and tight, which is where Retrace's R:R comes
  from. The on-chart **gauge uses a fixed 130 pt** stop instead (a research
  simplification). Trading QM by hand, the structural stop above the right-shoulder
  swing is tighter than 130 pt; if QM is ever automated, A/B structure-vs-fixed
  (fixed-pt has repeatedly beaten structural in FVGREV BTs — test both).
- **Depth grading is a dead end (tested).** A QM log study found **head-extension a
  red herring** and a **break-depth floor failed** as a filter (flip-model slot
  reshuffle, not a real edge). "Deeper / sharper grab = better" — the intuitive
  read — did *not* hold in the data, on either leg. Don't lean on the `deep` grade.
- **Volume on the grab (implemented — the one cue not yet ruled out).** The
  canonical grab prints on a **volume spike**, and that's the quality cue depth
  grading lacks — so it's now measured on the **grab bar** (the break-of-structure
  bar): `vol_ratio = volume / SMA(volume, volLen)`, flagged a spike at `≥ Grab
  Volume Spike × MA` (inputs under **Volume Confirmation**). It's captured at the
  *first* break, so Break and Retrace report the **same** grab volume. By default
  it's **recorded only** — emitted in the payload (`vol_ratio`, `vol_spike`) and
  marked on chart with an orange **◆** — and never blocks a fire, so detection is
  unchanged. Flip **Require volume-confirmed grab to fire** on to gate the gauge +
  alerts and A/B whether the spike actually pays (`requireVolConfirm`, default off).
  Skepticism still applies (most QM gates wash out in the flip-model reshuffle) —
  but unlike depth, this one hasn't been tested-and-failed yet.
- **Trend context (low priority).** QM shorts work best **after a clear uptrend**
  (that's what stocks the liquidity to grab), but there's no prior-trend filter and
  trend filters have repeatedly washed out in related BTs — note it as *why* the
  setup exists, not a filter to add.

## Tuning per chart timeframe

**Only the BOS break depth is per-timeframe.** Everything else is shared and
applies on whatever chart TF you're on (and to all HTF detections):

- **`BOS Break Depth (pts, per TF)`** — `5m / 15m / 30m / 1H / 4H` rows. The
  chart-native detector auto-picks the row matching your chart TF. **Your main
  per-TF sensitivity dial** — bigger = only decisive breaks, fewer/later fires.
- **Shared shape gates** (every TF): `Pivot Strength` (swing engine — bigger =
  fewer, more significant pivots but longer confirmation lag), `Min Head Extension
  (×ATR)`, `Retrace Tag Tolerance`, `Setup Window`, `Entry Mode`.

While tuning:
- **`Show HTF Config Panel`** (on by default) — bottom-left table of each TF's BOS
  depth + the shared gates it inherits, so you can see what's governing each TF.
- **`Show summary`** — the gauge summary/visuals default **off**. Turn `Show
  summary` back on temporarily to read simulated P&L / win-rate while you sweep,
  then turn it off again.
