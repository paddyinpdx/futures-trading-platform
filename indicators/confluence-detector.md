# PB Confluence Detector

`confluence-detector.pine` — a 5-minute cockpit that fires a heads-up when several
independent PB indicators all point the same way near price (an "A+ setup").

**Manual aid only.** It emits a plain-text `alert()` (Keryx TTS + optional push) and draws a
bottom-left status panel. It **never opens or qualifies a trade** — the human is the filter.

## The "vote" model

Rather than the detector reaching into ~30 individual level plots, **each source indicator
computes its own proximity/direction and exposes ONE integer "Confluence Vote" plot.** The
detector reads those plots via `input.source`, sums them, grades the cluster, and alerts.

Why: ~7 source slots instead of ~30; adding/renaming/removing a level *inside* a source is
transparent to the detector (it just joins that source's own scan); proximity stays
semantically correct per source (a line uses point distance, a zone uses inside/near-edge).

### Source bands

Each source plots `base + code`, where `base` identifies the indicator so the detector can
tell a healthy vote from a broken/mis-wired input. `na` = inactive (off / session-gated).

| Source | Base | Kind | Healthy values |
|---|---|---|---|
| PB Volume Profile HD | 10 | level | `10 + vote + approach·0.1` |
| PB Rolling VWAP | 20 | level | `20 + vote + approach·0.1` |
| PB Moving Averages | 30 | level | `30 + vote + approach·0.1` |
| PB Key Daily Levels | 40 | level | `40 + vote + approach·0.1` |
| PB 2-Day VWAP | 50 | level | `50 + vote + approach·0.1` |
| PB Adaptive RSI | 60 | directional | `60` none / `61` long / `62` short |
| PB Trend Regime Change | 70 | directional | `70` none / `71` bull / `72` bear |

**Level sources** plot `base + vote + approach·0.1`:
- `vote` = how many of that source's enabled levels are near price (capped; MAs and
  Rolling-VWAP cap at 2, the rest at 1), with hysteresis so it doesn't chatter at the edge.
- `approach` (the decimal) = the side price is approaching from: `.1` = nearest level **above**
  price (resistance test → short bias), `.2` = **below** (support test → long bias). The
  detector can't see the level prices, so each source encodes its own side; the detector nets
  them into a level-implied direction.

**Directional sources** have no levels — they encode a direction the detector uses to confirm
or fight the level bias.

## Scoring

Confluence is **directional** — opposing votes cancel, so a split cluster can't inflate the
grade (you can't count levels without direction):

```
net   = Σ level votes,  +vote for a long approach / −vote for a short approach
total = |net|  +  RSI vote (signed)  +  Trend-Regime penalty
```

- **Net direction** = the dominant side of the level approach votes — that's the **bias**, and
  `|net|` is the strength. Because the grade is built on `|net|`, a high grade *always* has a
  direction (no "A+ with no bias" — opposing votes can't sum to A+).
- **RSI is a signed vote:** `+1` when it agrees with the net direction (or the levels tie and
  RSI provides the direction), `−1` when it contradicts, `0` when absent. So a contradicting
  RSI *demotes* the grade rather than merely failing to confirm.
- **Trend Regime is a one-sided penalty:** `−1` when its regime runs **counter** to the setup
  direction (a counter-trend reversal is lower quality), `0` otherwise. e.g. a clean 5-long
  setup (A+) against the regime → 4 (A).

### Grade

Purely from `total` (thresholds are inputs):

| total | grade |
|---|---|
| ≥ 5 | **A+** |
| 4 | **A** |
| 3 | **B+** |
| ≤ 2 | B |

So RSI confirming can lift a 2-level setup to B+ (a weak setup "rescued"), and either RSI
contradicting or a counter-trend regime can knock a tier off.

### Direction

`setup_dir` is the **net dominant side** of the level approach votes (support below = long,
resistance above = short). RSI only breaks the tie when the votes are balanced. RSI and Trend
Regime affect the *score*, not the direction.

## Alerting

- **Minimum grade to alert** (dropdown, default **B+**) — fire only at this grade or better.
- **Alert on setups** — Both / Long only / Short only, gated by `setup_dir`.
- Fires once on the rising edge into a qualifying setup; re-arms when it stops qualifying.
- **Re-alert cooldown** (default **50 MNQ pts**, ×0.4 / ÷2.5 on MES/ES; `0` = off) — after an
  alert, price must travel at least this far before another can fire, so it doesn't repeat
  while price hovers at the same cluster.
- Message: `MNQ levels confluence indicates a B+ LONG setup.` Append a push token (`P1!` /
  `P2`) via the push-mode input.

## Panel (bottom-left)

One color convention across every row (both columns centered):

- **green ▲** = long / bull bias · **red ▼** = short / bear bias
- **⚪** = wired but no signal · **⚪ off** = source off / gated · **🔴 broken** = mis-wired

Rows: Confluence (grade), Bias, Alert Direction, Adaptive RSI, Trend Regime, then the five
level sources. Each source row shows its own `🔴 broken` when mis-wired, and a red banner
appears over the chart whenever any input is broken.

## Broken-input detection

`input.source` silently resets to the chart's `close` when a wired plot is renamed/removed on
a republish of **this** indicator. The band check catches that: an out-of-band value (a price,
or another source's band) reads **🔴 broken**, contributes 0 to the total, and raises the
banner — it can never inject a price into the score.

> **Republishing the detector resets its source wirings** (a TV limitation — `input.source`
> links don't survive a version swap of the consumer). The seven source slots are kept first
> and unchanged, and new inputs are only ever appended below, to maximize the chance the
> bindings survive. After a republish, re-point any slot that fell back to `close`.

## Wiring (one-time)

1. Add all seven source indicators + the Confluence Detector to a **5-minute** chart.
2. Set each of the seven `input.source` slots to the matching indicator's **`Confluence
   Vote`** plot.
3. Add one "Any `alert()` function call" alert on the Confluence Detector → Keryx webhook.

## Keryx backend

**No changes.** The plain-text alert uses the existing `tts_manual_alerts` path; push via the
existing `P1!` / `P2` token. The detector is purely a manual heads-up.

## Future (not wired)

- Tier-weighted votes if the flat count proves too noisy.
- A second "code" plot per source for per-level naming (alert says which *levels*, not just
  which *indicators*).
- Promote the confluence zone to a stored Keryx context level (needs the price, which the
  vote model doesn't carry).
