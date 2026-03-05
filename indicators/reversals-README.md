# Reversals Indicator — Known Behavior & Design Decisions

## Intra-Bar Detection & 1-Minute Confirmation

The reversals indicator uses a two-phase detection system on the 5-minute chart:

1. **Phase 1 (Signal Bar):** Pattern detection (Pinbar, Engulfment, Multi-Candle, etc.) runs on each tick of the forming 5m bar. When a pattern qualifies, it's stored as "pending" with a `?` label.

2. **Phase 2 (Confirmation Bar):** On the next 5m bar, 1-minute candle data (`request.security_lower_tf`) is checked for follow-through. If a 1m candle confirms the pattern (e.g., price exceeds the signal candle's high with sufficient body size), the alert fires immediately — not waiting for the 5m bar to close.

This design prioritizes **speed** — alerts fire as early as possible, often within 1-2 minutes of the confirmation bar opening.

## The Repainting Issue

### What happens

During real-time execution, Pine Script runs on every tick. A forming 5m candle's OHLC values change continuously. At some intermediate tick, the candle shape may temporarily meet pattern criteria (e.g., a lower tail > 40% of range qualifies as a Pinbar). The pending state is stored in `var` variables, which persist across ticks.

On the next bar, the 1m confirmation check runs against the stored pending values and may pass, firing a legitimate alert. The alert payload captures the signal candle's OHLC **as it was when the pattern was detected**, not the final closed values.

### What goes wrong on recalculation

When TradingView recalculates the chart (page refresh, timeframe change, reconnect, or periodic server-side recalc), every historical bar processes exactly once using its **final closed OHLC**. If the signal candle's final shape no longer meets the pattern criteria, no pending is stored, no confirmation runs, and no label is drawn.

**Result:** An alert that legitimately fired and triggered a trade has no visual trace on the historical chart. The alert table on the chart also loses the entry.

### Concrete example (2026-03-05)

- **11:50 AM PT:** A bullish Pinbar alert fired on MNQ with OHLC `O=24849.75 H=24873.25 L=24832 C=24865.25` and confidence 78%.
- The alert was received by Keryx, qualified, and opened a trade.
- **~15-20 minutes later:** The chart showed no Pinbar marker at that bar — the final closed candle's proportions no longer qualified.
- The alert's stored OHLC (from the detection tick) differed from the final bar's OHLC.

## Why We Keep This Behavior

### Speed matters

Waiting for the 5m signal bar to close before detecting patterns would add up to 5 minutes of latency. The 1m confirmation mechanism already filters out weak setups — a pattern must show follow-through on the next bar's 1m candles to fire.

### The chart is not the source of truth

Keryx's database is the authoritative record. Every alert is stored in `trade_alerts` with its full payload (OHLC, confidence, source, timestamp). The `/audit:trades` skill reconstructs OHLC candles from 5-second price data to validate trades — no screenshots needed.

### Repainting is quantifiable

The audit skill (Step 5.2) compares each alert's stored OHLC against the reconstructed final candle, reporting a repaint percentage. This tells us how often alerts fire on intermediate-tick patterns vs closed-bar patterns.

## Visual Persistence (Partial Mitigation)

Labels drawn during the live session persist as TradingView drawing objects through subsequent ticks and new bars. They survive for the duration of the session (potentially the full trading day). They only vanish on a full chart recalculation.

**Triggers for recalculation:**
- Browser refresh / page reload
- Changing the chart timeframe
- Changing any indicator input/setting
- TradingView reconnecting after a disconnect (internet blip, laptop sleep)
- Periodic server-side recalculations (rare, unpredictable)

## Affected Code Paths

All three pending-store paths use `var` variables that persist intermediate-tick state:

| Path | Detection Lines | Storage Variables |
|------|----------------|-------------------|
| Pinbar | ~657-737 | `pendingPinbarBar`, `pendingPinbarHigh/Low/Open/Close` |
| Non-Pinbar patterns | ~1373-1421 | `pendingBar`, `pendingHigh/Low/Open/Close` |
| Exceptional breakouts | ~1497-1542 | `pendingExceptionalBar`, `pendingExceptionalHigh/Low/Open/Close` |

## Alternative Considered & Rejected

**Gate detection behind `barstate.isconfirmed`** — Only detect patterns on closed bars, then still use 1m confirmation for speed on the next bar. This would eliminate repaint entirely but sacrifices the early detection that catches patterns mid-formation. Some valid setups only appear briefly during bar formation and wouldn't be detected at close. Decision: keep aggressive detection, rely on the database as source of truth.
