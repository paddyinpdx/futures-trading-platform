from datetime import date, datetime, timezone

from services.detection.pynecore_runner import (
    _build_alert_created_at,
    _filter_alerts_to_date_range,
    _normalize_lifecycle_mode,
    _normalize_price_source,
    _normalize_reentry_policy,
)
from services.detection.fvg_zone_state_engine import (
    ZoneStateEngineConfig,
    apply_zone_state_engine,
)


def test_normalize_price_source_accepts_known_values() -> None:
    assert _normalize_price_source("ibkr") == "IBKR"
    assert _normalize_price_source("DATABENTO") == "DATABENTO"
    assert _normalize_price_source("ALL") is None
    assert _normalize_price_source("") is None
    assert _normalize_price_source(None) is None
    assert _normalize_price_source("unknown") is None


def test_normalize_lifecycle_mode_defaults_for_unknown_values() -> None:
    assert _normalize_lifecycle_mode("zone_state_v1") == "zone_state_v1"
    assert _normalize_lifecycle_mode("legacy") == "legacy"
    assert _normalize_lifecycle_mode("unknown") == "legacy"


def test_normalize_reentry_policy_defaults_for_unknown_values() -> None:
    assert _normalize_reentry_policy("none") == "none"
    assert _normalize_reentry_policy("on_extreme_break") == "on_extreme_break"
    assert _normalize_reentry_policy("on_depth_delta") == "on_depth_delta"
    assert _normalize_reentry_policy("unknown") == "on_depth_delta"


def test_build_alert_created_at_uses_bar_date_and_confirm_time() -> None:
    bar_ts = int(datetime(2026, 2, 24, 16, 0, tzinfo=timezone.utc).timestamp())

    created_at = _build_alert_created_at(bar_ts, "08:20")

    assert created_at == datetime(2026, 2, 24, 16, 20, tzinfo=timezone.utc)


def test_filter_alerts_to_date_range_drops_warmup_day_alerts() -> None:
    prev_day_bar = int(datetime(2026, 2, 23, 16, 0, tzinfo=timezone.utc).timestamp())
    target_day_bar = int(datetime(2026, 2, 24, 16, 0, tzinfo=timezone.utc).timestamp())

    alerts = [
        {"source": "FVGREV", "bar_timestamp": prev_day_bar, "confirm_time": "08:20"},
        {"source": "FVGREV", "bar_timestamp": target_day_bar, "confirm_time": "08:20"},
    ]

    filtered = _filter_alerts_to_date_range(alerts, date(2026, 2, 24), date(2026, 2, 24))

    assert len(filtered) == 1
    assert filtered[0]["bar_timestamp"] == target_day_bar


def test_zone_state_engine_blocks_second_alert_when_reentry_disabled() -> None:
    alerts = [
        {
            "source": "FVGNEW",
            "tvid": "K100001",
            "ticker": "MNQ",
            "type": "demand",
            "high": 24867.2,
            "low": 24835.2,
            "bar_timestamp": 1700000000,
        },
        {
            "source": "FVGREV",
            "tvid": "K200001",
            "ticker": "MNQ",
            "direction": "bullish",
            "extreme": 24860.0,
            "zone_low": 24835.2,
            "zone_high": 24867.2,
            "zone_tvid": "K100001",
            "bar_timestamp": 1700000300,
        },
        {
            "source": "FVGREV",
            "tvid": "K200002",
            "ticker": "MNQ",
            "direction": "bullish",
            "extreme": 24859.0,
            "zone_low": 24835.2,
            "zone_high": 24867.2,
            "zone_tvid": "K100001",
            "bar_timestamp": 1700000600,
        },
    ]

    filtered, traces = apply_zone_state_engine(
        alerts,
        config=ZoneStateEngineConfig(reentry_policy="none"),
        emit_trace=True,
    )

    kept_fvgrev = [a for a in filtered if a.get("source") == "FVGREV"]
    assert len(kept_fvgrev) == 1
    assert any("reason=already_alerted" in line for line in traces)


def test_zone_state_engine_requires_depth_delta_for_reentry() -> None:
    alerts = [
        {
            "source": "FVGNEW",
            "tvid": "K300001",
            "ticker": "MNQ",
            "type": "demand",
            "high": 24867.2,
            "low": 24835.2,
            "bar_timestamp": 1700000000,
        },
        {
            "source": "FVGREV",
            "tvid": "K400001",
            "ticker": "MNQ",
            "direction": "bullish",
            "extreme": 24860.0,
            "zone_low": 24835.2,
            "zone_high": 24867.2,
            "zone_tvid": "K300001",
            "bar_timestamp": 1700000300,
        },
        {
            "source": "FVGREV",
            "tvid": "K400002",
            "ticker": "MNQ",
            "direction": "bullish",
            "extreme": 24858.5,
            "zone_low": 24835.2,
            "zone_high": 24867.2,
            "zone_tvid": "K300001",
            "bar_timestamp": 1700000600,
        },
        {
            "source": "FVGREV",
            "tvid": "K400003",
            "ticker": "MNQ",
            "direction": "bullish",
            "extreme": 24854.9,
            "zone_low": 24835.2,
            "zone_high": 24867.2,
            "zone_tvid": "K300001",
            "bar_timestamp": 1700000900,
        },
    ]

    filtered, _ = apply_zone_state_engine(
        alerts,
        config=ZoneStateEngineConfig(
            reentry_policy="on_depth_delta",
            reentry_buffer_points=5.0,
        ),
        emit_trace=False,
    )

    kept_fvgrev = [a for a in filtered if a.get("source") == "FVGREV"]
    assert [a.get("tvid") for a in kept_fvgrev] == ["K400001", "K400003"]


def test_zone_state_engine_supports_transient_zone_reversal_before_fvgnew() -> None:
    alerts = [
        {
            "source": "FVGREV",
            "tvid": "K500001",
            "ticker": "MNQ",
            "direction": "bearish",
            "extreme": 24865.0,
            "zone_low": 24853.0,
            "zone_high": 24865.2,
            "zone_tvid": "K900001",
            "bar_timestamp": 1700000000,
        },
        {
            "source": "FVGNEW",
            "tvid": "K900001",
            "ticker": "MNQ",
            "type": "supply",
            "high": 24865.2,
            "low": 24853.0,
            "bar_timestamp": 1700000300,
        },
        {
            "source": "FVGREV",
            "tvid": "K500002",
            "ticker": "MNQ",
            "direction": "bearish",
            "extreme": 24867.0,
            "zone_low": 24853.0,
            "zone_high": 24865.2,
            "zone_tvid": "K900001",
            "bar_timestamp": 1700000600,
        },
    ]

    filtered, traces = apply_zone_state_engine(
        alerts,
        config=ZoneStateEngineConfig(
            reentry_policy="on_extreme_break",
            allow_transient_zone_on_reversal=True,
        ),
        emit_trace=True,
    )

    kept_fvgrev = [a for a in filtered if a.get("source") == "FVGREV"]
    assert len(kept_fvgrev) == 2
    assert all("zone_tvid=K900001" in line for line in traces if "source=FVGREV" in line)


def test_zone_state_engine_trace_emits_precheck_when_side_empty() -> None:
    alerts = [
        {
            "source": "FVGREV",
            "tvid": "K600001",
            "ticker": "MNQ",
            "direction": "bearish",
            "extreme": 24865.0,
            "zone_low": 24853.0,
            "zone_high": 24865.2,
            "zone_tvid": "K960001",
            "bar_timestamp": 1700000000,
        }
    ]

    _, traces = apply_zone_state_engine(
        alerts,
        config=ZoneStateEngineConfig(reentry_policy="on_extreme_break"),
        emit_trace=True,
    )

    rev_trace = next(line for line in traces if "source=FVGREV" in line)
    assert "pre_reason=side_has_no_available_zones" in rev_trace
    assert "pre_demand_total=0" in rev_trace
    assert "pre_supply_total=0" in rev_trace
    assert "pre_side_available=0" in rev_trace


def test_zone_state_engine_trace_emits_candidate_present_precheck() -> None:
    alerts = [
        {
            "source": "FVGNEW",
            "tvid": "K970001",
            "ticker": "MNQ",
            "type": "supply",
            "high": 24865.2,
            "low": 24853.0,
            "bar_timestamp": 1700000000,
        },
        {
            "source": "FVGREV",
            "tvid": "K700001",
            "ticker": "MNQ",
            "direction": "bearish",
            "extreme": 24866.0,
            "zone_low": 24853.0,
            "zone_high": 24865.2,
            "zone_tvid": "K970001",
            "bar_timestamp": 1700000300,
        },
    ]

    _, traces = apply_zone_state_engine(
        alerts,
        config=ZoneStateEngineConfig(reentry_policy="on_extreme_break"),
        emit_trace=True,
    )

    rev_trace = next(line for line in traces if "source=FVGREV" in line)
    assert "pre_reason=candidate_present" in rev_trace
    assert "pre_supply_total=1" in rev_trace
    assert "pre_supply_available=1" in rev_trace
    assert "pre_side_available=1" in rev_trace
