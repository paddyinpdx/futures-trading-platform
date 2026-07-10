"""TV alert coverage — what Keryx expects to receive, and how long silence may last.

`alert_observations` answers "what arrived." This answers "what should have."

Scope is deliberately narrow. It covers the sources whose silence is *informative*:
a per-bar level feed that stops is a dead TradingView alert, full stop. It does NOT
attempt the wrong-chart-timeframe detection, the six-status taxonomy, or the
heartbeat-attested trade-alert indicators — those stay with the existing
`/check-indicators-health` endpoint. See `plans/tv-alert-coverage-phase0.md`.

**This table is hand-maintained on purpose.** It cannot be derived from the .pine
files: `3HL`/`3LH` are constructed dynamically (the source token IS the pattern, so
no string literal exists), and `RSICTX`/`MACTX`/`SPXCTX`/`ADCTX` are Pine-Log CSV
prefixes that never reach a webhook — a grep-derived registry would mint four
permanently-dead phantoms.

**`expected` encodes operator intent to receive, not chart presence.** Keryx sees
webhooks, never charts. An indicator sitting on a chart with its alert deleted is
indistinguishable from a dead indicator — that is exactly how MES `2DVW` went dark
for 41 days (2026-05-29 → 2026-07-09) while the indicator stayed on the chart.
"""

from typing import Final

COVERAGE_TICKERS: Final[frozenset[str]] = frozenset({"MES", "MNQ"})

# source -> how stale (minutes) before silence means something is wrong.
#
# Thresholds are measured, not guessed. Observed inter-arrival on prod over the five
# trading days to 2026-07-10 (p95, both tickers, live rows only):
#
#     RVW  5.0m   VPL  5.0m   2DVW  5.0m MNQ / 10.0m MES   MA  240m   KDL  930m
#
# Age is wall-clock, not open-market time. Two consequences:
#
# 1. Right after a reopen, every feed looks ancient. Prod: per-bar sources fall silent at
#    ~14:01 PT and resume ~15:05 (the 14:15-15:00 maintenance halt), so at 15:02 the last
#    observation is 61 min old while `is_market_open` already reports OPEN. Excluding the
#    halt window is NOT sufficient — the clock does not reset at reopen. `REOPEN_GRACE_MIN`
#    below is what actually fixes it. Same shape at the Sunday 15:00 PT reopen.
#
# 2. Any source firing less often than daily must survive a long weekend. Friday's last
#    KDL (15:00 PT) to Monday's first (06:35 PT) is 63.6h; add a holiday Monday and it is
#    87.6h. Hence the 4-day floor on KDL and the 5-day floor on FVGNEW. Coarse by
#    construction: those two catch a dead alert in days. The per-bar sources are the fast
#    tripwire.

# Staleness is only judged once the feed has been expected for this long without a break.
# Must exceed the slowest per-bar cadence (MES 2DVW at 10m) so a healthy feed has emitted
# at least once since the reopen, and must be short enough that a genuinely dead feed is
# still caught within the session.
REOPEN_GRACE_MIN: Final[int] = 25
EXPECTED_SOURCE_MAX_AGE_MIN: Final[dict[str, int]] = {
    "RVW": 20,
    "VPL": 20,
    "2DVW": 35,  # MES emits every 10m, not 5m
    "RSIDIR": 20,
    "TRCDIR": 20,
    "MA": 300,  # timeframe.change('240')
    "KDL": 5760,  # per-session; 4d spans a holiday weekend
    "FVGNEW": 7200,  # event-driven; 5d. A quiet week is not a dead chart.
}
