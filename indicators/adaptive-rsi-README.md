# PB Adaptive RSI — Reading & Tuning Guide

Companion notes for `adaptive-rsi.pine`. The base indicator is a third-party
**adaptive RSI** (logit-smoothed, volatility-normalized, plotted as candles). What
this document is really about is the layer built on top of it: a **daily-VWAP ±1σ/±2σ
regime machine** that decides *which* RSI extreme is tradeable and *which way*.

Everything here is a **companion/heads-up surface** — TTS + push, drawn markers. It
never opens a Keryx trade. The one machine-readable output is the `RSIDIR` feed into
the native confluence engine, which is unrelated to the VWAP layer.

## The one fact everything rests on: 50 IS the 14-bar RMA

Every RSI component in this script has the form `50 + 50·(price − middle_X) / den`,
where `den > 0` always and `middle_X` is the Wilder RMA updated with that component.
Substitute and the terms cancel:

```
middle_H = (1 − SF)·middle[1] + SF·high
RSI_H < 50  ⟺  high < middle_H
            ⟺  high·(1 − SF) < (1 − SF)·middle[1]
            ⟺  high < middle[1]
```

Same for open, low and close. So:

- **The 50 line, in price space, is exactly `ta.rma(close, 14)` of the previous bar.**
- The denominator drops out, so the *side* of 50 is volatility-invariant. Only the
  *distance* from 50 is volatility-scaled.
- An RSI candle whose high never reaches 50 is a price bar that never traded up to its
  own 14-bar mean. A run of them is the cleanest definition of trend persistence there is.

This is why the discovery triggers below are measured against **50** and not against the
overbought/oversold bands. In a downtrend price cannot reach its own short-term mean, so
RSI never sniffs the OB band — a 50-tag that fails *is* the relative extreme.

## The five regimes

The daily VWAP (21:00-PT anchored, from `utils.anchored_daily_vwap` — the same
accumulator `rolling-vwap.pine` draws on the price chart) plus its ±1σ and ±2σ bands
define a five-state machine. **Each outer state has exactly one direction, and the two
outer pairs point opposite ways.**

| Mode | Where price is | Regime | Play |
|------|----------------|--------|------|
| `0`  | inside ±1σ | balance | fade an extreme **across** to the far band (either side) |
| `+1` | past +1σ | discovery ↑ | band is support → **LONG** the retest |
| `-1` | past −1σ | discovery ↓ | band is resistance → **SHORT** the retest |
| `+2` | past +2σ | exhaustion ↑ | the move is overextended → **SHORT** back toward +1σ |
| `-2` | past −2σ | exhaustion ↓ | the move is overextended → **LONG** back toward −1σ |

So **+1σ→+2σ is the trend zone (join it) and beyond +2σ is the exhaustion zone (fade
it)** — a long above the band becomes a short as price stretches further. This is the
one counter-intuitive thing in the whole design; the status label is deliberately
coloured by the *trade* rather than by the side price is on, so past +2σ it goes red
even though price is at the top of the range.

**State transitions** advance only on a confirmed close (no repaint; a wick through a
band can't flip the mode). Escalating **outward** (`0 → ±1 → ±2`) takes any close beyond
the band; retreating **inward** takes a close back in by `vwapHyst` σ. Without that
buffer, price hugging a band edge chops the mode — and its alert — bar after bar.

## Triggers: LOCATION + REJECTION

A setup is an extreme **plus a bar turning off it**. An extreme with no rejection is
just extension. The threshold for "extreme" is whatever the regime can actually reach.

| Mode | Location | Rejection |
|------|----------|-----------|
| **balance** | open past a gray S/R band edge (`\|RSI_O − 50\| ≥ Z_ins`) | the candle sides with the fade |
| **discovery** | price back within `vwapTagTol` σ of the band (measured on the **wick**) | `RSI_H ≥ 50` and close back **below** it (mirror for longs) |
| **exhaustion** | open past a gray S/R band edge | the candle sides with the fade |

Two details that were arrived at the hard way:

**The tag is a wick event, never a close.** The tag is price stretching *up* to the −1σ
band; the rejection is what drags the close back *down*, away from it. A close-based tag
test fights the signal — the cleaner the rejection, the further the close ends up from
the band and the more certainly it gets rejected. `vwapTagLookback` (default 3 bars)
exists because the poke and the rejection candle need not be the same bar.

**Exhaustion reuses balance's trigger shape, not discovery's.** A capitulation does not
bounce to its own mean before it turns. On 2026-07-13 the RSI bottomed at **30.7** on the
−2σ pierce and reversed from there: never near 50 (so discovery's rule would have missed
it) and never into the oversold band at 27.7 (so an OB/OS rule would have missed it too).
Hence the gray-band edge, and no tag requirement — price is already past the band it's
fading from.

## Quality score → push priority

Two independent points. They set **priority** and never suppress: a marginal setup still
speaks, just quietly. **You are the filter, not the indicator.**

- **+1 depth** — *discovery:* the wick actually **reached** the band (`tagBy ≤ 0`) rather
  than merely coming within tolerance. *Balance/exhaustion:* the open reached the
  red/green OB/OS band.
- **+1 candle** — the body sides with the trade **and** is `engulf` or `strong` (same
  definitions the candle alert uses, so there's one place to tune them).

**Score 2 → solid marker + ` p1` push. 0–1 → faded marker, TTS only.**

Depth is measured on the *tag* in discovery rather than on an RSI band because the RSI
bands are unreachable in that regime — that's the premise the whole branch rests on. On
2026-07-13 the best bounce under −1σ reached `RSI_H 52.3` against a gray-band edge at
59.1, so an RSI-band depth test scores 0 forever and no discovery setup could ever reach
P1.

## The pane: what to read, and what will lie to you

Three objects: **lines = regime, ▲/▼ = setup, candle = the RSI.** (The markers are
labels, not plotshapes — hover one for the regime, the play, the target price and the
score.)

The VWAP and its σ bands are drawn **in RSI space** by feeding each price back through
the RSI's own components:

```
RSI(P) = 50 + 50·(P − middle_P) / (CC_vol_P · (Length − 1))
```

**Read their position against the candle. Never read their slope, and never read the
gap as a distance.** Three traps, in descending order of how badly they'll fool you:

1. **The slope routinely inverts.** The plotted value is not the VWAP's level — it's the
   VWAP's distance from the 14-bar RMA. The origin of RSI space (the 50 line) *is* the
   RMA, and the RMA moves. In a downtrend the RMA falls faster than the VWAP, so the gap
   widens and the pane's VWAP line **rises while the price-chart VWAP falls**. No absolute
   slope survives a transform whose origin is a moving mean. This is correct behaviour,
   not an artifact — a rising line means "price is getting further below VWAP in
   normalized terms" — but its tilt carries no tradeable information.
2. **The gap is in bar-volatility units, not σ.** The pane normalizes by `CC_vol` (~1 pt
   on a quiet grind); σ is session dispersion (~13 pts). A candle 20+ RSI points below
   the −1σ line can be **half a σ** from it in price. This is exactly why the status
   label prints `out` and `tag` in σ — those are the numbers the trigger uses.
3. **It saturates.** As a price runs away, `CC_vol_P` grows with it and the ratio tends
   to ±1, so a far-off VWAP flattens toward 0/100 instead of leaving the pane. A line
   pinned near the edge means "far away", not "at the extreme". The ±2σ lines saturate
   hardest — read them as a boundary the candle crosses, never as a distance.

## Index charts (SPX): the MES proxy

An index has no volume, so no VWAP can be computed on it. On `syminfo.type == 'index'`
the regime is sourced from a futures analog (`vwapProxySym`, default `CME_MINI:MES1!`).

**The proxy's close/high/low ride back on the same `request.security` call as its bands,
and the comparison happens entirely in the proxy's own frame.** MES trades at a drifting
basis to cash SPX, so comparing SPX's price to MES's band prices would be offset by that
basis. Reading MES against MES makes the basis irrelevant, and MES's balance-vs-discovery
state is the one you want on an SPX chart anyway.

The RSI-space lines are **suppressed** under the proxy: they'd map an MES price through
the chart symbol's `middle`/`CC_vol`, silently comparing two price frames. The shading
and the alerts still work.

## Alerts

All plain-text (no pipe delimiter), so the Keryx webhook routes them through the
source-less "manual TV alert" path: TTS-announced, never stored. All are confirmed-close
only, and all respect `bar_index > Length`.

| Alert | Fires when |
|-------|-----------|
| **Band tag** | the bar's RSI *range* pierces the OB/OS reversal band (`RSI_H > 50 + OO_ins` / `RSI_L < 50 − OO_ins`) |
| **Engulfing / strong candle** | an RSI body bracketing the prior N bodies and closing opposite, or a body ≥ `strengthMult` × the prior average — each on the correct side of the midline |
| **Divergence** | regular RSI/price divergence on the RSI's own pivots |
| **VWAP mode change** | the debounced regime flipped. No RSI extreme required — this is the weather report |
| **VWAP setup** | a triangle printed. This is the trade cue; ` p1` appended at score 2 |

The two VWAP alerts additionally respect a **21:00–05:00 PT quiet window** (the freshly
re-anchored band is hair-thin, so price sits "outside" it trivially and every night would
otherwise open with junk discovery alerts — the same window `rolling-vwap.pine` uses for
its σ labels) and the **≤1H timeframe gate** (the 21:00-PT anchor only lands on a bar
there; above it the VWAP never re-anchors and runs cumulative).

**Cooldowns** (`cooldownBars`, default 6) rate-limit each alert kind, and for the VWAP
setups they gate the **marker as well as the alert**, so the chart and the alert stream
agree.

**Escalation override:** a strictly higher-scoring setup breaks through an unexpired
cooldown. A plain first-come-first-served cooldown is worse than none at the moment it
matters — on 2026-07-13 a score-0 short fired at 11:40 (bullish candle, closed 49.2, a
hair under 50) and then swallowed the engulfing score-1 rejection at 12:05 five bars
later. Suppress repetition, never escalation.

## Debugging: `Debug logging (VWAP setups)`

One line per confirmed bar → Pine Logs (toolbar → Pine Logs, downloadable). It reports
**every** failing condition per side, not just the first — a first-failure-wins version
misattributes exactly when you're using it to calibrate:

```
VWAPSETUP 2026-07-13 12:10 | mode=-1 src=7566.5 vwap=7586.12 +1σ=7598.8 −1σ=7573.45 σ=12.67
  | outBy=0.55σ tagBy=0.17σ tagTol=0.25σ
  | RSI o=50.1 h=51.6 l=44.6 c=44.9 up=false engulf=true strong=false
  | LONG wrong-mode score=0 | SHORT FIRED score=1 | quiet=false
```

- **`outBy`** — how far the *close* sits past the band that defines the mode, in σ.
  Goes **negative** when price has closed back inside but hysteresis still holds the mode.
- **`tagBy`** — how far the best *wick* over the lookback fell **short** of the band, in σ.
  **This is the number the tolerance is compared against.** `≤ tagTol` qualifies; `≤ 0`
  means the wick actually reached the band (the discovery depth point).
- Reasons: `not-at-±1σ-tag`, `no-50-tag` / `no-50-fail` / `no-50-dip` / `no-50-reclaim`,
  `open-not-oversold` / `candle-not-up` (and mirrors), `wrong-mode`, `cooldown`,
  `tf>1h` / `no-vwap` / `sigma=0`.

**Calibration worked example.** On 2026-07-13 six bars logged `not-at--1σ-tag`, which read
like the 0.25σ tolerance was too tight. Every one of them *also* logged `no-50-tag` — their
RSI highs were 38–48, nowhere near 50 — so the tolerance had cost exactly zero signals.
Loosening it would have added nothing. **This is why the log reports all failures**: the
tag gate got the blame purely because it happened to be checked first.

## Tuning notes

- **`vwapTagTol` (0.25σ)** — validated as non-binding on 2026-07-13; leave it until you see
  setups you'd have taken dying on it *without* also failing the 50-test.
- **`vwapHyst` (0.1σ)** — on MES, σ ≈ 12–14 pts intraday, so 0.1σ is only ~1.3 pts of
  buffer. If the mode flickers at a band edge, this is the dial (0.25 is a reasonable
  next step). Widen this before widening the bands.
- **`vwapExhaustSigma` (2.0)** — the exhaustion boundary. A −2σ pierce is brief by nature
  (2026-07-13's lasted 3 bars), so expect the state to be short-lived.
- **P1 is currently rare by construction.** On the day this was built, every fire scored
  0 or 1 and nothing pushed. If a week of fires produces no score-2, the depth thresholds
  are too strict — `tagBy` and the RSI open values in the log are what answer that.

## Plot budget

The script sits at the edge of Pine's hard **64-plot ceiling** (it hit `RE10140` at 65
during development). This is why:

- Setup markers are **labels**, not `plotshape` — labels cost nothing against the ceiling,
  and that's what bought the ±2σ lines. They also carry tooltips, which plots can't.
- Marker quality rides on **opacity, not size** (`size` must be a compile-time constant;
  `color` can be a series, so one plot does both tiers).

Anything new that plots needs something removed first. Cheapest sacrifices: the `Dots`
plot (line-mode only) or an unused `plotbar`/`plotcandle` variant.

## Pine footguns hit while building this

- **`for i = 0 to array.size(x) - 1` does not skip on an empty array.** Pine decrements
  when the end value is below the start, so `0 to -1` runs the body with `i = 0` and the
  first `array.get` throws. (Bit `key-daily-levels.pine`, not this file — but it will
  recur.)
- **A continuation line indented by a multiple of 4 is parsed as a new block.** A
  multi-line ternary works only if the continuation indent is *not* a multiple of 4.
- **A function with history references must be called on every bar** (`CW10004`).
  `rsi_of_price` reaches back through `middle[1]` / `CC_vol[1]` / `close[1]`, so it is
  called unconditionally and the *result* is gated — never the call.
- **Functions must be declared before use** — Pine resolves in declaration order.
