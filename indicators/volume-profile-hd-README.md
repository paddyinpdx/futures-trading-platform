# PB Volume Profile HD

A high-definition volume profile built on the shared `PBUtilsLib` engine (same
1-minute binning / POC / Value-Area math as **PB Volume Profile Levels**). It is the
volume-profile half of the operator's **VWAP Wave** stack — a visual *context* tool,
not a signal generator. Run it on an intraday MES1!/MNQ1! chart.

It renders, for the **current session** (RTH or overnight) or a **composite** of the
last N RTH sessions: a full histogram (total / up-down / delta), POC / VAH / VAL,
HVN/LVN nodes, an optional **second profile alongside** (any current/previous session
or the composite), a POC-migration read, and **multi-day composite HVN/LVN bands**.

---

## How to interpret & trade it

> One-line mental model from auction theory: **price rotates and rests at HVNs, and
> rockets through LVNs.** Everything below follows from that.

These are **context, not triggers.** Use them to know *where* to be interested; use
your intraday setups (FVGREV, VWAP/σ touches, key levels) for *when* to act. The edge
is **confluence** — a profile level that lines up with the daily VWAP, a σ-band,
VAH/VAL, or a key level is a far higher-quality spot.

### HVN bands / shelves — acceptance ("fair value")
Lots of contracts traded here, so large players have positions to defend.
- **Support/resistance + magnet.** Price tends to slow and rotate around an HVN.
  Approaching from outside, expect S/R and a stall/test.
- **Fade-into zones.** A move *into* an HVN (especially a first touch) is where
  reversals/stalls cluster.
- **Targets.** A shelf in your direction is a logical take-profit (price stalls
  there). The biggest HVN ≈ the composite POC = strongest magnet / fair value.
- **Caution:** *inside* an HVN it's chop — a poor place to chase breakouts.

### LVN bands / gaps — rejection / fast-move
Little traded here — the market rejected these prices and moved through fast.
- **Rejection boundary.** Approached from one side, price often bounces off the LVN
  edge (it won't enter the void) — a reversal spot.
- **Breakout accelerant.** Once price *closes through* an LVN, expect a fast move to
  the next HVN. So an LVN break = momentum, and the **next HVN is the target**.
- **Do not put stops inside an LVN** — price whips through them.

### The two combined — core plays
1. **Rotation (range):** price leaves one HVN → slingshots through the LVN → lands at
   the next HVN. Enter on the LVN break, target the next shelf.
2. **Reversal:** take reversal setups *at HVN tests* and *at LVN-edge rejections* —
   a defined level to lean on, stop just beyond the band.
3. **Regime read:** chopping around an HVN = balanced (fade extremes); breaking an
   LVN = discovery (go with it).

### Practical filters
- **Don't fade *into* an LVN** (price accelerates, it won't reverse there).
- **Don't expect a clean breakout *inside* an HVN** (it'll chop).
- Prefer bands that **stack with another tool** (VWAP, σ-band, VAH/VAL, key level).

### POC / VAH / VAL (the session profile's own levels)
- **POC** = the single highest-volume price = that session's fair value / magnet.
- **VAH / VAL** = the edges of the ~65% value area. Acceptance above VAH / below VAL =
  value migration (trend); rejection back inside = rotation/balance.

### Up / Down / Delta histogram
Each row's volume can render as **Total**, **Up/Down** (buyer green vs. seller red), or
**Delta** (the dominant side). Watch for **absorption** — heavy seller (red) volume at
a level that price nonetheless *holds* means buyers are soaking up the supply (bullish);
heavy buyer volume that price can't hold is the reverse. Delta tells you *who won the
auction* at each price.

### The additional profile
The main profile (**Profile source**: Current Session or Composite) is pinned far
right, nearest price. **Show additional profile alongside** draws a second one to its
left — **Current Session**, **Previous RTH Session**, **Previous ON Session**, or
**Current Composite**. Two common pairings:
- **Current Session + Current Composite** — today's auction against the multi-day value
  backdrop.
- **Current Session + Previous RTH/ON** — is the live session **accepting** prior value
  (overlapping value areas → balance) or **rejecting** it (separated → initiative /
  trend)? Secondary levels are tagged `Cur` / `pRTH` / `pON` / `Comp`.

### POC migration
The top-right tag reads whether the per-session POC has stepped **up** (bullish value
migration), **down** (bearish), or stayed **balanced** across the stored sessions —
a coarse structural-bias read.

---

## What the composite bands actually are

The last **N completed RTH sessions** (the "Composite RTH sessions" count) are merged
into one profile. On that composite, the indicator finds each contiguous **HVN shelf**
(a run above the threshold) and **LVN gap** (a thin run below it), ranks them
strongest-first (HVN by peak volume, LVN by thinnest), caps them at "Max bands each,"
and auto-excludes the distribution's edge **tails**.

**Rendering:** each band is a **solid center bar** at the zone's midpoint. If the
actual shelf/gap is **wider than the bar**, **dotted upper/lower boundary lines + text
price labels** mark its true extent — so a tight node stays a clean thin bar while a
wide shelf shows how much room it covers. Bands extend left across the chart as
multi-day context.

**Verify against the source:** set *Profile source → Composite* to render the exact
merged histogram in the margin — the center bars sit on its fattest shelves / thinnest
gaps, and the boundary lines bracket their width. The Debug log reports each band's
center, raw zone (`lo..hi`), height, and `mag` (peak/trough volume = strength).

### Choosing the lookback — and reading a gapped composite

There is **no single best session count** — it's regime-dependent:
- **Ranging / HTF consolidation → longer (10+ sessions)** for a robust value picture.
- **After a big move or gap → shorter (2–3 sessions)** so the composite reflects the
  *current* regime, not stale value.

Why: after a large overnight **gap**, no contracts trade in the gapped price zone, so a
composite that spans it **splits into two clusters with a void between** (a bimodal
profile). That void is real structure — a **giant unfilled LVN/gap** (a magnet/target)
— but the composite is also now **blending two regimes**, which is exactly why a long
lookback misleads after a big move. In that state:
- The composite **POC and HVN/LVN bands** stay useful — they mark the real shelves in
  each cluster and the void as a gap.
- The composite **VAH/VAL are *not* meaningful** — a single value area dragged across a
  void pins VAH/VAL in thin areas (often at a cluster's extreme). VAH/VAL are a
  single-session concept; on a composite, trust the **POC + bands**.

---

## Settings reference

| Group | Key inputs |
|---|---|
| **Profile** | Profile source (Current Session / Composite), Composite RTH sessions (5), Value Area Volume % (65), HVN core %, full-size (NQ/ES) volume, Show additional profile alongside (Off / Current Session / Previous RTH / Previous ON / Current Composite — default Current Composite) |
| **Histogram** | Show histogram, Volume mode (Total / Up-Down / Delta), rows, max width, Base offset, Flip horizontally, solid background panel, bar border (+ min-range gate) |
| **Levels & Nodes** | Show POC/VAH/VAL (POC orange, VAH lime, VAL purple), HVN/LVN nodes, pivot width, HVN/LVN % thresholds, node min-range gate, colors |
| **VA Migration** | Show POC migration read |
| **Composite Bands** | Show bands, HVN/LVN toggles, band resolution, HVN/LVN % thresholds, Max bands each (8), Band height (auto 10 NQ / 2 ES), colors, Debug logging |

Symbol-aware "auto" defaults (via `syminfo.root`): node min-range 125 NQ / 50 ES,
bar-border min-range 200 NQ / 80 ES, composite band height 10 NQ / 2 ES.

---

## Caveats

- **Manual aid, not a signal.** The composite bands are a slow, structural backdrop
  that refreshes each RTH close. They say *where* to be interested, not *when* to
  pull the trigger. Let confluence + your own read be the filter — the human is the
  edge here, not the band.
- Local dev has no live prices; profiles populate from TradingView's intraday data on
  an MES1!/MNQ1! chart (full-size NQ/ES volume by default for a deeper POC).
- Dual view caps rows per profile to stay within Pine's 500-drawing budget; widen
  Base offset so both profiles clear price.
