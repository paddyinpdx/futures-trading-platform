# PB Volume Profile HD

A high-definition volume profile built on the shared `PBUtilsLib` engine (same
1-minute binning / POC / Value-Area math as **PB Volume Profile Levels**). It is the
volume-profile half of the operator's **VWAP Wave** stack — a visual *context* tool,
not a signal generator. Run it on an intraday MES1!/MNQ1! chart.

It renders, for the **current session** (RTH or overnight) or a **regime-aware
composite** of recent RTH sessions: a full histogram (total / up-down / delta),
POC / VAH / VAL, HVN/LVN nodes, an optional **second profile alongside** (any
current/previous session or the composite), a POC-migration read, **multi-day
composite HVN/LVN bands** (drawn 1:1 with the profile's own nodes),
**composite POC/VAH/VAL context bars** (CPOC / CVAH / CVAL), and the **prior
RTH session's POC/VAH/VAL** as standing reference lines (absorbed from the
retired PB Volume Profile Levels).

**Volume source:** on a micro chart the profile is built from the **full-size
sibling (NQ/ES)** by default — institutional, higher-notional, most-watched volume.
The micros actually carry more *contract count*, but that's largely retail; the
full-size profile is the one institutions defend and other traders reference, so its
levels are more self-fulfilling. Price/ticks are identical, so every level still
applies to the micro you trade. (Trade-alert indicators like fvg/ematag deliberately
stay on native mini volume — map = institutional, triggers = the instrument you trade.)

---

## How to interpret & trade it

> One-line mental model from auction theory: **price rotates and rests at HVNs, and
> rockets through LVNs.** Everything below follows from that.

These are **context, not triggers.** Use them to know *where* to be interested; use
your intraday setups (FVGREV, VWAP/σ touches, key levels) for *when* to act. The edge
is **confluence** — a profile level that lines up with the daily VWAP, a σ-band,
VAH/VAL, or a key level is a far higher-quality spot.

### HVN — high-volume node ("sticky")
- **Acceptance / fair value.** Lots of business done here, so price pauses and rotates
  around it. The biggest HVN ≈ the (composite) POC = the strongest magnet.
- **Support/resistance + stall.** Approaching an HVN from outside, expect a stall/test —
  a place price slows.
- **A fade location.** Mod 4 lists an HVN edge as a valid FVAE fade spot, co-equal with
  the ±1SD band edge and the IB extreme.
- **Breakouts stall at prior-day HVN.** Mod 3: expect a discovery move to pause or
  reverse when it runs into a prior-session HVN — so it's both a target and a caution.
- **A take-profit shelf.** An HVN in your direction is a logical scale-out (price stalls
  there).
- **Caution:** *inside* an HVN it's chop — a poor place to chase a breakout.

### LVN — low-volume node ("thin")
- **Rejection edge / poke-and-snap-back.** Approached from one side, price tends to
  reject off the LVN edge (it won't sit in the void) → a reversal/fade spot. Mod 5's
  VWAP/POC scalp (Setup A) is explicitly best when price pokes an LVN and snaps back.
- **Breakout accelerant.** Once price *closes through* an LVN, expect a fast move to the
  next HVN. So an LVN break = momentum, and the next shelf is the target.
- **Fast-travel target.** When sliced, price travels quickly across the gap — the LVN
  itself is a "get there fast" zone.
- **Don't put stops inside an LVN** — price whips through them.
- **Don't fade *into* an LVN** — reject at the *edge*, not mid-void (price accelerates
  through, it won't reverse there).
- **A return/failure marker.** Mod 4's RTV bonus signal: the failed-discovery reversal
  often happens near a known LVN (or resistance).

### The two combined
- **Regime tell:** chopping/rotating around an HVN = balance → fade; closing through an
  LVN = discovery → go with it. This is one of the cleaner "is it balance or discovery?"
  reads HD can actually see.
- **POC as pivot (Mod 5):** price pivots around the POC; fades target back to it.
- **Prep:** Mod 8 has you mark untested LVNs and composite/HTF profile edges pre-market —
  an untested LVN is a likely revisit/target later in the day.
- **It's confluence, not a standalone trigger.** The course keeps HVN/LVN as *where to be
  interested*; the actual entry still comes off the VWAP band + an acceptance/order-flow
  confirmation. "Lean on the level, stop just beyond it."

### POC / VAH / VAL (the session profile's own levels)
- **POC** = the single highest-volume price = that session's fair value / magnet.
- **VAH / VAL** = the edges of the ~65% value area. Acceptance above VAH / below VAL =
  value migration (trend); rejection back inside = rotation/balance.

### Prior RTH POC / VAH / VAL (standing reference lines)
The **last completed RTH session's** POC/VAH/VAL draw as horizontal cross-lines + labels
(VAH lime, POC gray, VAL purple) — the levels **PB Volume Profile Levels** used to plot,
now native to HD (HD absorbed them when VPL was retired). Yesterday's value area is the
day's first reference: opening **inside** it = balance/acceptance, opening or breaking
**outside** it = initiative. Hidden on 1H+ charts. The **POC** matches VPL's exactly;
**VAH/VAL** follow HD's *Value Area Volume %* (set it to 70 to match VPL's old 0.70).

### Up / Down / Delta histogram
Each row's volume can render as **Total**, **Up/Down** (buyer green vs. seller red), or
**Delta** (the dominant side). Watch for **absorption** — heavy seller (red) volume at
a level that price nonetheless *holds* means buyers are soaking up the supply (bullish);
heavy buyer volume that price can't hold is the reverse. Delta tells you *who won the
auction* at each price.

### The additional profile
The **Main Profile** (Current Session or Composite) is pinned far right, nearest price.
**Additional Profile** (default **Off**) draws a second one to its left — **Current
Session**, **Previous RTH Session**, **Previous ON Session**, or **Current Composite**.
Two common pairings:
- **Current Session + Current Composite** — today's auction against the multi-day value
  backdrop.
- **Current Session + Previous RTH/ON** — is the live session **accepting** prior value
  (overlapping value areas → balance) or **rejecting** it (separated → initiative /
  trend)? Secondary levels are tagged `Cur` / `pRTH` / `pON` / `Comp`.

When a profile **is the composite** (Main or Additional), its POC/VAH/VAL render at
**50% transparency** (to set it apart from a full-opacity session profile) and obey the
**Show composite profile lines** toggle (default **off** → labels only, no lines). The
standing **CPOC / CVAH / CVAL** context bars (below) carry the composite levels across
the chart regardless.

### POC migration
The **main POC label** is colored and prefixed with a **green ↑ / red ↓** arrow by value
migration — **today's developing-session POC vs yesterday's completed RTH POC** (up =
bullish, down = bearish, no arrow = balanced). A coarse intraday structural-bias read; it
wobbles early in the session until today's profile fills in.

---

## What the composite bands actually are

Recent completed RTH sessions are merged into one profile (see *Regime-aware composite*
below for which sessions). On that composite, the indicator marks each **HVN node**
(local volume peak) and **LVN node** (local volume trough) — the **same local-pivot
detection the displayed profile uses for its own nodes**, on the same grid and
thresholds — so each band sits **1:1 on a node**. They're ranked strongest-first (HVN
by peak volume, LVN by thinnest) and capped at "Max bands each."

**Rendering:** each band is a **fixed-height solid bar** anchored on the node's price,
extending left across the chart as multi-day context, drawn at **60% transparency**.
The strongest LVN (**rank 1**) gets a **black border**. A black `ℹ️ sessions/rank` tag
(e.g. `ℹ️ 2/1` = a 2-session composite, this is the #1 band) sits at the bar's right edge;
**hover the ℹ️** for that node type's HVN/LVN trade logic.
> ⚠ **The bar's height/size means nothing** — it's a fixed marker, not a measure of the
> gap's width or the node's strength. Read each bar as a *point* (the thin/fat price),
> not a zone. Strength is conveyed by the **rank** in the label (and `score` in the
> Debug log: HVN fullness / LVN emptiness, 0–100, relative to the composite POC).

**Composite level bars (CPOC / CVAH / CVAL):** the composite's POC (orange), VAH
(lime), and VAL (purple) also draw as the same left-extending bars, with their own
toggles (both **POC band** and **VAH/VAL bands** default on — but note the gap caveat
below for CVAH/CVAL). These are standing reference levels independent of which profile is
displayed.

**Verify against the source:** set *Main Profile → Composite* to render the exact merged
histogram in the margin — because bands and nodes now share the grid + thresholds, each
band lands on one of the profile's `Comp HVN/LVN` node lines. The Debug log reports each
band's `anchor`, `mag`, `score`, and `rank`, plus a `[NODES]` line listing the profile's
node prices to cross-check.

### Regime-aware composite — and reading a gapped composite

The composite no longer blindly merges the last N sessions. Starting from the most
recent completed RTH, it **walks backward and keeps each older session only while its
value area still overlaps the reference by ≥ `Composite min VA overlap %`** (default
25%), then **stops at the first session that doesn't**. So the composite **self-shortens
after a regime break** (e.g. a selloff drops the pre-selloff sessions). The
`sessions/rank` label tells you how deep it currently reaches.

- **Composite overlap reference** — what each older session is tested against: *Most
  recent session* (default — "sessions whose value still resembles today's"), *Previous
  included session* (tolerates slow drift, breaks at a sharp gap), or *Running
  composite*.
- **Max composite RTH sessions** (default 10) — a **ceiling**, not the depth. The
  overlap filter auto-trims within it; it only binds when the filter is off (0%) or the
  regime has stayed coherent past the cap.
- Set **min overlap = 0** to disable the filter (blind merge up to the max).

**Reading a gapped composite:** after a large overnight **gap**, no contracts trade in
the gapped zone, so a composite spanning it **splits into two clusters with a void
between** (bimodal). That void is real structure — a **giant unfilled LVN/gap**
(magnet/target). The overlap filter usually trims the pre-gap sessions away, but if you
loosen it:
- The composite **POC and HVN/LVN bands** stay useful — real shelves per cluster, the
  void as a gap.
- The composite **VAH/VAL are *not* meaningful** — a single value area dragged across a
  void pins them in thin areas. VAH/VAL are a single-session concept; on a composite,
  trust **POC + bands**. (CVAH/CVAL bands are on by default, but treat them as unreliable
  when the composite spans a gap.)

---

## Settings reference

| Group | Key inputs |
|---|---|
| **Profiles** | Main Profile (Current Session / Composite), Additional Profile (Off [default] / Current Session / Previous RTH / Previous ON / Current Composite), Base offset (110) |
| **Profile Settings (all profiles)** | Value Area Volume % (65), HVN core % of POC, Use full-size (NQ/ES) volume (on) |
| **Composite Profile** | Max composite RTH sessions (10, a ceiling), Composite overlap reference (Most recent session), Composite min VA overlap % (25; 0 = off), Show composite profile lines (off) |
| **Histogram** | Show histogram, Volume mode (Total / Up-Down / Delta), rows, max width, Flip horizontally, solid background panel, bar border (+ min-range gate) |
| **Levels & Nodes** | Show POC/VAH/VAL (POC orange, VAH lime, VAL purple), HVN/LVN nodes, pivot width, HVN/LVN % thresholds, node min-range gate, colors |
| **Prior RTH Levels** | Show prior-RTH POC/VAH/VAL (on) — last completed RTH's levels as horizontal cross-lines + labels (VAH lime, POC gray, VAL purple), line width; hidden on 1H+ charts |
| **VA Migration** | Show POC migration read |
| **Composite Bands** | HVN bands (off) / LVN bands (on) / POC band (on) / VAH-VAL bands (on), band resolution, HVN/LVN % thresholds, Max bands each (8), Band height (auto 13 NQ / 2.6 ES), colors, Debug logging |

Symbol-aware "auto" defaults (via `syminfo.root`): node min-range 125 NQ / 50 ES,
bar-border min-range 200 NQ / 80 ES, composite band height 13 NQ / 2.6 ES.

In **Composite** mode the bands are bound to the displayed profile's grid + node
thresholds (so they nest 1:1 with the nodes); the Composite Bands group's *band
resolution* and *HVN/LVN %* inputs then have no effect — they only apply when a
non-composite profile is shown.

---

## Caveats

- **Manual aid, not a signal.** The composite bands are a slow, structural backdrop
  that refreshes each RTH close. They say *where* to be interested, not *when* to
  pull the trigger. Let confluence + your own read be the filter — the human is the
  edge here, not the band.
- **Band size is cosmetic.** A bar's height/thickness encodes nothing — a trivial thin
  spot and a huge gap get the same bar. Read each as a *point* (rank shows strength),
  not a measure of the zone's width.
- **Full-size volume = institutional, by design** (not "deeper"): the micros carry more
  contract count, but the full-size profile is the higher-notional, most-watched one.
  Profiles populate from TradingView's intraday data on an MES1!/MNQ1! chart.
- **Engine not re-validated since the v112 refactor.** HD shares `PBUtilsLib`'s binning
  with VPL; VPL's alert/CSV equivalence hasn't been re-confirmed post-refactor. The
  *prices* are real, but treat the shared engine as assumed-correct until verified.
- Dual view caps rows per profile to stay within Pine's 500-drawing budget; widen
  Base offset so both profiles clear price.
