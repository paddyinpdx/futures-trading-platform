# PB Power Move — Design & Session Notes

Personal working notes on the `PB Power Move` (PWR) indicator. Loaded from `power-move.pine` on TV as a custom indicator. This file captures the signal design, backtest results, and decisions from the Apr 17-18 2026 development session so a future session can pick up without re-deriving context.

---

## What PWR detects

A **5-minute bar** that has committed decisively in one direction out of recent tight action, with three firing paths:

### Path A: Standard PWR

Six gates, all must pass on a single 5m bar:

1. **Big body:** `body ≥ kBody × median(body, prior 10 bars)` — default kBody=2.5
2. **Decisive close:** `close-side tail / range ≤ kTail` — default kTail=0.20
3. **Displacement:** close beyond prior-10 high (bull) or prior-10 low (bear) — `requireDisplacement=true`
4. **Consolidation pre-context:** `prior-10 range / signal range ≤ kConsol` — default kConsol=1.5. Captures breakout-of-coil; rejects pullback-in-trend false positives.
5. **Cooldown:** no same-direction PWR in last 10 bars (opposing resets cooldown)
6. **Non-doji:** open ≠ close

### ~~Path B: Opening Range Breakout (ORB)~~ — removed v0.21

ORB was a whipsaw-open-reversal detector (close breaks opening range after range contained an opposing PWR). Removed in v0.21 after the Apr 18 backtest on `DEFAULT - MNQ` produced only 8 ORB trades / $212 / 38% WR over 3.5 months — too rare and inconsistent to carry edge. No good algorithmic way to detect the exact whipsaw-reversal setup. VREV and RCLM cover similar territory better.

### Path B: V-Reversal (VREV)

100% body-reclaim reversal, two variants:

- **Back-to-back:** init bar at [1], completing bar at [0]. Completing close reclaims ≥ `kVrevReclaim` (default 0.95) of the init body. Direction of init is opposite to completing.
- **Sandwich:** init bar at [2], tiny-body pivot at [1], completing bar at [0]. Middle body ≤ `kVrevMid` × init body (default 0.30). Completing close reclaims ≥ `kVrevReclaim` of init body.

Noise filters (added v0.13 after the v0.12 deployment showed way too many fires in chop; relaxed v0.14 after v0.13 cut the canonical Feb 11 07:30 example; v0.15 added an absolute point floor):

- Init bar body ≥ `kVrevInit` × prior-N median body (default 1.2)
- Completing bar body ≥ `kVrevInit` × prior-N median body (same threshold — symmetric reversal)
- Init AND completing bar body ≥ `kVrevMinPts` absolute points (default 25, MNQ-tuned). Floors the relative gate in quiet regimes.
- Completing bar's close-side tail ≤ `kTail` (reuses the standard 0.20 threshold)

Fires on the completing bar. Bypasses cooldown/displacement/consolidation — VREV has its own shape-based criteria.

Reclaim formula (same for bull and bear): `reclaim_level = init_close + kVrevReclaim × (init_open − init_close)`. Bull requires `close ≥ reclaim_level`; bear requires `close ≤ reclaim_level`. Both reduce to "completing close within (1 − kVrevReclaim) of init_open".

Added v0.12 based on hand-picked examples (Feb 11 07:25 sandwich, Feb 23 08:10 back-to-back, Feb 24 06:35 RTH-open sandwich). All three would have failed standard PWR's consolidation/displacement gates; VREV is the path that catches them.

**Backtested verdict (Apr 18, v0.15 vs v0.11 baseline, 110 vs 195 trades, 3.5mo):** VREV has no standalone entry edge. fixed30: baseline +$11.9K / PF 2.04 → with VREV-as-entry +$6.1K / 1.27. Wider stops flip to net losses. Combining VREV-as-exit (opposing VREV closes PWR) + same-direction veto (skip PWR if same-dir VREV fired in last 15-30 bars) can beat baseline by +$2K on wider stops, but the gain is modest and overfit to the 3.5mo window.

Conclusion: **VREV patterns require contextual judgment that is too complex to code reliably.** VREV still plots triangles on the chart as a visual cue for manual trading, but does NOT fire webhook alerts, CSV log entries, or populate the on-chart alert table by default. Toggle `alertOnVrev` to re-enable for research only.

v0.16 split `isSignal` (plot gate) from `isAlertFire` (webhook/CSV/table gate) to implement the visual-only default. v0.17 distinguishes VREV-only bars with hollow △/▽ characters (vs filled triangles for PWR/ORB); a bar that fires as both PWR and VREV shows the filled triangle (PWR takes visual priority).

### Path C: Structure Reversal (RCLM)

Simple reclaim rule added v0.18: when a PWR/ORB/VREV fires, its OPEN becomes a "challenge level." If a later bar's close retraces through that open within `kRclmAnchor` bars (default 20), fire RCLM in the opposite direction.

- Each opposing signal is consumed on first reclaim (one-shot — the same original signal won't trigger repeated RCLMs)
- Arrays of unreclaimed opposing opens clear at every RTH session start so overnight state doesn't leak into the day
- Visual-only by default (`alertOnRclm=false`) — solid blue triangle pointing in the RCLM direction (`shape.triangleup` below bar for bull, `shape.triangledown` above bar for bear), size.small. Blue distinguishes RCLM from PWR/ORB (lime/red triangles) and VREV (hollow lime/red triangles). Still visual-only; does not fire webhook/CSV alerts.

Conceptual basis (user's words): "if a VREV or PWR fires and price retraces through the open of that signal candle within n bars, then it's a reversal." Matches the "grind higher until it breaks free of the opposing signal" pattern.

**Backtested verdict (Apr 18, v0.19 vs baseline, 3.5mo MNQ)**: RCLM as a trade entry trigger is net-negative. Adding RCLM-only alerts to the PWR+ORB stream dropped fixed30 P&L from +$11.7K (PF 2.01) → +$8.5K (PF 1.41), and turned fixed75 from +$9.9K → +$1.8K. On wider stops + RCLM + VREV combined, the strategy goes negative. v0.20 flipped `alertOnRclm` default to `false` — RCLM stays visual-only like VREV.

---

## Current version

**v0.21** (Apr 19 2026)

Pine source: `indicators/power-move.pine` (≈360 lines).

Local file is the source of truth. User deploys by copy-paste; do not push via MCP (see `feedback_tv_mcp_when_not_to_use.md` in memory — user found MCP "too slow" after many iterations).

---

## Alert payload format

Pipe-delimited, Keryx webhook convention. As of v0.21 (ORB removed, payload shrunk to 13 fields):

```
SRC|TVID|TICKER|DIR|RM|BM|TR|DISP|O|H|L|C|VREV_GAP
```

| Field | Meaning |
|---|---|
| SRC | `PWR` \| `VREV` \| `RCLM` — the path that fired (priority PWR > VREV > RCLM) |
| DIR | `bullish` \| `bearish` |
| RM | range multiple vs prior-10 median |
| BM | body multiple vs prior-10 median |
| TR | close-side tail ratio (0-1) |
| DISP | `y` \| `n` (close beyond prior-10 extreme) |
| VREV_GAP | `0` (back-to-back) \| `1` (sandwich) when SRC=VREV, else `0` |

CSV Pine Logs RTH-only gated by `csv_rth_only` input (default `true`). On-chart triangles still plot on all sessions; on-chart alert table also RTH-only.

---

## Best backtest config (validated Apr 18)

**Simulator:** `plans/pwr_profitability.py`
**Log used:** `pine-logs-PB Power Move_b3fb5.csv` (v0.11, 15-min ORB, Jan 4 - Apr 17 2026)

| Setting | Value |
|---|---|
| Stop | fixed 30 pts |
| Breakeven | stop → entry when peak P&L ≥ +80 pts |
| Flip exit | close on opposing PWR, open opposite direction |
| EOD | close at 13:00 PT (RTH close) |
| Position | 3 MNQ contracts, $2/pt |
| Session | RTH only (06:30-13:00 PT entries) |

**Result across Jan 4 - Apr 17 2026 (~3.5 months, 110 trades):**

- **Net P&L: +$11,706**
- **Profit Factor: 2.01**
- Win rate: 26.4%
- Avg winner: $805
- Avg loser: −$144
- Avg duration: 66 min

**ORB sub-group (9 trades):**

- Net: +$1,584
- PF: 2.26
- Avg/trade: +$176

**February 2026 net: +$6,249** (6 winning days, 10 losing, 1 flat). Winners skewed to 1-2 days carrying the month (+$3,334 on 02/12, +$2,424 on 02/26).

---

## Key session findings (chronological)

### Signal refinement — each fix reduced noise

| Version | Change | Trade count | P&L impact |
|---|---|---|---|
| v0.1 | Baseline body + tail + range | very noisy | — |
| v0.2 | Median (not mean) references — robust to outlier flushes | same | — |
| v0.3 | Range-gate toggleable; off by default | same | — |
| v0.4 | Alert table on chart | same | — |
| v0.5 | Cooldown bars (10, opposing-resets) | — | — |
| v0.6 | Require displacement | cut 55% | "looks much cleaner" |
| v0.7 | Cooldown 20→10 bars | tiny +17% | — |
| v0.8 | Consolidation pre-context filter (kConsol=1.5) | cut further | killed false-positive pullback bars |
| v0.9 | CSV RTH-only filter | no P&L effect | — |
| v0.10 | ORB path added | +8-9 ORB fires | +$549 aggregate vs v0.9 |
| v0.11 | IS_ORB/ORB_WIN fields in payload | — | enables simulator to skip trap-reversal on ORB alerts |

### Exit-rule experiments (what DIDN'T work)

- **Trap-reversal rule** (opposing PWR within 3 bars → re-engage in original direction): caught 3 trades over 3.5 months, +$576 total. Superseded by ORB path, which is more principled and fires more often. Still enabled in sim for older logs missing the IS_ORB field.
- **Scale-out 2 contracts at +80** (4 contracts total, BE at +80): −$1,380 vs +$3,192 baseline. Upscaling contracts amplified losses without proportional win capture because only 16% of trades reach +80 at fixed30.
- **3-tier TP (+60 sell 2, +100 sell 1, runner; BE at TP1):** −$5,278. Caps upside too aggressively.
- **3-tier TP with BE at TP2 only or no BE:** worse still. The signal isn't consistent enough for tiered TP structures with a tight stop.

### Conclusion on exits

**Simpler is better.** Single BE at +80 with 3 contracts on fixed30 stop wins outright. More elaborate exit schemes just cap winners.

### CRITICAL BUG discovered and fixed (Apr 18)

**7-minute timezone bug** in the simulator was silently poisoning every backtest for weeks:

- `from constants.market import PT_TZ` imported pytz's America/Los_Angeles
- `datetime.replace(tzinfo=pytz_tz)` attaches the ancient LMT offset (−07:53), not PST (−08:00)/PDT (−07:00)
- Net effect: every alert entry was timestamped 7 minutes EARLY
- Trades entered before the bar actually closed, hit stops on pre-bar movement, reported impossible "exit at 11:53 for a 12:00 entry"

**Fix:** use `zoneinfo.ZoneInfo("America/Los_Angeles")` directly inside `pwr_profitability.py` instead of pytz. See the explicit override at the top of that file.

**Impact of fix:**

| Mode | Pre-fix | Post-fix |
|---|---|---|
| fixed30 | +$3,192 (PF 1.22) | **+$11,706 (PF 2.01)** |
| fixed50 | −$3,186 | +$8,888 |
| fixed60 | −$2,481 | +$9,000 |
| fixed75 | −$4,308 | +$9,932 |

**All prior-session claims about P&L / exit rules are suspect** — they were computed with the 7-min skew. Post-fix, the strategy is meaningfully profitable. User's "looks mostly profitable" eyeball assessment turned out to be correct; the simulator was wrong.

---

## Signal quality metrics (MFE/MAE)

Max Favorable / Adverse Excursion analysis across all 114 alerts (v0.11 log, post tz-fix):

| Horizon | MFE p25 | MFE median | MFE p75 | MAE p25 | MAE median | MAE p75 | MFE ≥ 60 | MAE ≤ 30 |
|---|---|---|---|---|---|---|---|---|
| 30m | 8 | 45 | 94 | 28 | 64 | 113 | 37% | 28% |
| 60m | 10 | 49 | 126 | 32 | 68 | 122 | 43% | 24% |
| EOD | 18 | 98 | 222 | 40 | 82 | 149 | 53% | 21% |

**Read:** signal is directionally good (median EOD MFE +98pts), but takes deep adverse heat first (median MAE 82). 72% of signals have MAE > 30 within 30 min. A 30pt stop is inside typical noise — losers come fast, winners need time.

---

## Known limitations & gaps

1. **No structural awareness.** Displacement is horizontal (prior-N extreme), consolidation is horizontal (prior-N range). Diagonal trendline breaks (classic TL breakdowns) aren't caught unless the TL break coincidentally also breaks a horizontal level. See 03/23 06:35 discussion — an ascending trendline break was an obvious short but PWR didn't fire.

2. **ON session is noise-heavy.** Previously tested with ON enabled; too chaotic without structural gates. Current config is RTH-only. Future: ON via Keryx structural filters (FVG zones etc.).

3. **Cluster/pullback false positives.** PWR can fire on pullback bars that technically break the prior-10 extreme but are really just trend continuation retracements. The consolidation filter helps but isn't perfect.

4. **Local DB has no live prices.** Apr 16-17 2026 "$0 EOD" exits in the simulator are data artifacts — no tick data for recent dates yet. Affects any near-live analysis.

---

## Files

| Path | Purpose |
|---|---|
| `indicators/power-move.pine` | Pine Script v6 source (deployed to TV as "PB Power Move") |
| `indicators/power-move.md` | This doc |
| `plans/pwr_profitability.py` | Backtest simulator — parses Pine log CSV, simulates trades with stop/BE/flip/EOD, reports by mode/session/direction/ORB |

The Pine file uses `paddyinpdx/PBUtilsLib/34` for shared utilities (RTH session detection, TVID generation, CSV logging helpers).

---

## Next steps (open items)

1. **Ship PWR to Keryx as a trade alert source.** Add to `TRADE_ALERT_SOURCES`, wire through `TradeAlertQualifier`. Expected: structural gates (opposing conviction, level congestion, zone proximity) push PF above 2.01 by filtering setups PWR can't see.

2. **Trendline-break detector.** Separate indicator (`PB Trendlines` or similar) emitting its own source (`TLBRK`). PWR + TLBRK combined would catch the 03/23-style diagonal breakdowns PWR misses.

3. **More data.** 3.5 months of post-fix data is tight. Six months+ of production data would validate the PF 2.01 edge isn't a regime artifact of Jan-Apr 2026.

4. **Re-run older analyses.** Everything computed before the tz fix is suspect. If any prior finding was directionally important (e.g., the trap-reversal experiment, scale-out tests), worth re-confirming.

---

## Session one-line summary

Built a 5m MNQ "signal candle + ORB" detector through 11 iterations, cleaned to PF 2.01 / +$11.7K over 3.5 months on the simplest exit rules (fixed30 stop, BE at +80, 3 contracts, RTH-only). Discovered and fixed a pytz/zoneinfo bug that was silently clipping every backtest by 7 minutes. Integration into Keryx's trade alert pipeline is the next meaningful unlock.
