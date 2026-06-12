# Market Structure: BOS and CHoCH

A working reference on Break of Structure (BOS), Change of Character (CHoCH), their internal/swing variations, and how to turn them into a tradeable, backtestable signal.

---

## 1. The foundation: structure is a sequence of swings

Price moves in swing highs and swing lows. The *sequence* of those pivots defines the trend:

- **Uptrend** = higher highs (HH) + higher lows (HL)
- **Downtrend** = lower lows (LL) + lower highs (LH)

That's the whole basis — essentially Dow Theory in newer vocabulary. BOS and CHoCH are just labels for two different *kinds* of break in that sequence. The vocabulary is not itself an edge.

---

## 2. BOS — Break of Structure (continuation)

A BOS is a break **in the direction of the existing trend**.

- In an uptrend: price takes out the prior swing high → new HH → bullish BOS.
- In a downtrend: price takes out the prior swing low → new LL → bearish BOS.

A BOS says *"the move you're in is still alive."* There can be many BOSes in a single trend — each one is the trend confirming itself.

---

## 3. CHoCH — Change of Character (reversal warning)

A CHoCH is the **first break against the trend**.

- In an uptrend (HH/HL): price drops through the most recent higher low → bearish CHoCH.
- In a downtrend (LL/LH): price breaks above the most recent lower high → bullish CHoCH.

That broken pivot was the floor (or ceiling) the trend was standing on. Breaking it is the first structural evidence control has shifted.

**The relationship is the key insight:**

> CHoCH is the first domino; BOS is the follow-through.
> CHoCH → (bias flips) → BOS, BOS, BOS in the new trend → eventually another CHoCH.

**Confirmation note:** many traders only trust a break when the candle *body closes* beyond the level, not just a wick. Body-close confirmation reduces fakeouts at the cost of a slightly later signal.

---

## 4. Internal vs swing structure

This is the fractal layer. The terms get used two valid ways — don't conflate them:

**1. Two pivot scales on one chart (the LuxAlgo usage).**
Run two pivot lookbacks at once. Swing structure uses a long lookback (e.g. 50) and tracks the *major* pivots that define the dominant trend. Internal structure uses a short lookback (e.g. 5) and tracks the *minor* swings forming *inside* each major leg. One swing leg contains several internal BOSes/CHoCHs.

**2. Multi-timeframe.**
Higher-timeframe structure (e.g. 1H on MNQ) is the "swing" picture; the lower timeframe inside it (e.g. 1m–5m) is the "internal" picture.

Either way:

> **Swing structure defines bias. Internal structure refines timing.**

A swing CHoCH is a big deal (dominant trend may be turning). An internal CHoCH is small — usually just a pullback within the larger swing trend. The trap is reacting to an internal CHoCH as if it were a swing reversal.

---

## 5. How to trade with it

Structure gives **context**, not entries by itself. The standard playbook — which slots into an FVG workflow:

> Structure tells you direction and timing. A POI (FVG or order block) tells you the price level.

1. **Set bias from swing structure.** On the higher timeframe: HH/HL or LL/LH? That's your only-trade-this-direction filter.

2. **Continuation entries (higher probability — trading *with* swing bias):**
   - Wait for a swing BOS to confirm the trend is pushing.
   - Let price pull back into the FVG / order block left by that impulsive leg.
   - Inside that POI, watch for an *internal* CHoCH in your trade direction — the pullback exhausting and the micro-trend re-aligning with the swing trend.
   - Enter there. Stop beyond the swing point that defined the structure.

3. **Reversal entries (lower hit-rate, higher R):**
   - A *swing* CHoCH against the dominant trend is the trigger.
   - Strongest when it also **swept liquidity** first (the final high ran stops above a prior high before failing). Liquidity grab + CHoCH is the classic reversal signature.

4. **Use structure as invalidation, not just entry.** The pivot that defined the break is your line in the sand — concrete, codeable levels for both signal and stop.

**Two caveats:**
- Pivot definition is subjective; change the lookback and the structure relabels. Pin down your pivot definition before backtesting or it won't be reproducible.
- This is a framing layer, not a standalone edge. The edge comes from *what you combine it with* and from validating on data.

---

## 6. Is "CHoCH then BOS within n candles" a good signal?

Short answer: the instinct is sound and matches how disciplined SMC traders filter — but the *why* changes how you should build it.

### Why a lone CHoCH is unreliable
At any scale, a CHoCH fires on *every* pullback that breaks the last counter-pivot. Most are just deeper retracements that then resume the original trend — the CHoCH gets "reclaimed." High false-positive rate by construction.

### Why "CHoCH → confirming BOS" is stronger
It's **not** that you got a second break. It's *what has to happen between them*. For a clean confirming BOS, price must:

1. bounce after the CHoCH,
2. fail to make a new high (form a **lower high**), then
3. break down through the CHoCH's low.

That **failed counter-rally (the lower high) is the actual information** — the market tried to resume the old trend and couldn't. The BOS is just the moment that failure becomes visible. The combo works because it requires a failed rally, not because two events beat one.

### What this means for the backtest
If you define the confirming BOS loosely ("any new low within n bars"), then in a strong reversal the BOS is nearly guaranteed to follow — you've added a **delay, not a filter**. The rule only earns its keep to the extent that a meaningful fraction of CHoCHs *don't* get a confirming BOS.

**Measure the base rates first, before win rate:**
- Of all CHoCHs, what fraction get a confirming BOS within the window vs. reclaim?
- How do forward returns of those two buckets differ?

If they barely differ, the BOS isn't doing work. If the reclaim bucket is systematically a fakeout, that's the edge.

### On the `n candles` parameter
Be wary of a fixed integer — it invites overfitting and is regime-sensitive on MNQ (volatility clusters; 5 bars at lunch ≠ 5 bars on a CPI spike). Two cleaner alternatives:

- **Structural timeout (preferred):** the confirming BOS must arrive *before price reclaims the swing high that preceded the CHoCH*. Frame it as a race — armed on CHoCH, fires on BOS-down, disarms if price closes back above the pre-CHoCH pivot, whichever comes first. Window defined by a meaningful level; invalidation logic falls out for free.
- **Vol-normalized time cap:** if you want a time bound, normalize by ATR or session so it generalizes across regimes.

Use both (structural invalidation OR vol-normalized timeout, whichever hits) and let the backtest show which gate is binding.

### Three things to build in

- **Use it as a bias gate, not an entry.** Entering at the confirming BOS often means price has already traveled (mediocre R:R). Higher-R version: CHoCH→BOS flips you to "hunting shorts," then wait for the retrace into the FVG / supply zone the impulse left behind for the actual trigger. The structure combo is the regime filter; the FVG is the entry.
- **Be explicit about scale.** Swing CHoCH confirmed by swing BOS ≠ internal CHoCH→internal BOS noise. Strongest construction: swing-level CHoCH for bias, drop to internal structure for BOS confirmation and entry timing. Don't let the legs float across scales or the stats get muddy.
- **Guard against look-ahead (Python port).** `pivothigh`/`pivotlow` confirm a pivot only `k` bars *after* it forms — a swing at bar `t` isn't knowable until `t+k`. Easy to write Python that treats a pivot as known in real time, which inflates results and won't reproduce live. Detection must only use bars closed at decision time.

### Bottom line
The hypothesis is defensible by construction and worth building. Don't call it "a very good signal" until the base-rate split earns it — the logic guarantees it's *defensible*; only the data can show it's *good*. The magnitude lives almost entirely in **how often CHoCH-without-BOS is the tell.**

---

## Quick reference

| Term | Direction vs trend | Meaning | Reliability alone |
|---|---|---|---|
| **BOS** | With trend | Trend continuation | Confirms existing trend |
| **CHoCH** | Against trend | First reversal warning | Low (high false-positive) |
| **Swing** structure | — | Defines bias | Slower, higher conviction |
| **Internal** structure | — | Refines timing | Faster, noisier |
| **CHoCH → BOS** | Reversal then new-trend continuation | Failed counter-rally confirmed | Strong *if* base rates show CHoCH-without-BOS is meaningfully different |
