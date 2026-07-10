"""Chart-timeframe normalization for inbound TV alerts.

The expected-alert registry now lives in `constants/coverage.py` (one `SourceSpec`
per alert). This module keeps only the wire-format helper shared by the alert
handlers: TradingView payloads stamp the chart TF two ways — the bare
`timeframe.period` form ("1"/"5"/"60") and the `chartTfLabel` form ("1m"/"1H") —
and `alert_observations` stores the canonical resolution string.
"""

# chartTfLabel form (emitted by fvg/lrc/pivot) -> timeframe.period form (emitted
# by the daily heartbeat and the rest). The observed side stores the period form.
_TF_LABEL_TO_PERIOD: dict[str, str] = {
    "1m": "1",
    "3m": "3",
    "5m": "5",
    "15m": "15",
    "30m": "30",
    "1H": "60",
    "2H": "120",
    "4H": "240",
    "1D": "D",
}


def normalize_chart_tf(raw: str | None) -> str | None:
    """Normalize a chart-TF token to TradingView's resolution string.

    Accepts both the bare ``timeframe.period`` form ("1"/"5"/"60") and the
    ``chartTfLabel`` form ("1m"/"1H"); passes unknown values through unchanged.
    """
    if not raw:
        return None
    token = raw.strip()
    if not token:
        return None
    return _TF_LABEL_TO_PERIOD.get(token, token)
