"""Unit tests for the EMATAG prime fingerprint + cause attribution.

Covers services/ematag_prime.py: fingerprint stability/sensitivity, the
offset-map version hash, and build_causes' dotted-path attribution.
Design: plans/ematag-backtest-prime-guard.md
"""

from datetime import date

import pytest

from services.ematag_prime import build_causes, compute_ematag_payload, offset_map_version
from subscribers.ematag_detector_subscriber import EMATAG_DETECTOR_VERSION

from tests.unit.conftest import make_profile_settings


class _FakeRollRepo:
    """Stand-in for ContractRolloverRepository.get_roll_schedule."""

    def __init__(self, rows):
        self._rows = rows

    async def get_roll_schedule(self, ticker):
        return self._rows


def _roll(roll_date, month, year, offset):
    return {
        "roll_date": roll_date,
        "expiry_month": month,
        "expiry_year": year,
        "offset_points": offset,
    }


_ROLLS = [
    _roll(date(2026, 3, 16), "H", 26, 214.50),
    _roll(date(2026, 6, 15), "M", 26, 301.25),
]


# --- offset_map_version ---------------------------------------------------


@pytest.mark.asyncio
async def test_offset_map_version_stable_and_ignores_null_offsets():
    base = await offset_map_version(_FakeRollRepo(_ROLLS), "MNQ")
    # An undetected future roll (offset_points NULL) must not change the hash.
    with_null = await offset_map_version(
        _FakeRollRepo(_ROLLS + [_roll(date(2026, 9, 14), "U", 26, None)]), "MNQ"
    )
    assert base == with_null


@pytest.mark.asyncio
async def test_offset_map_version_flips_on_value_and_on_new_roll():
    base = await offset_map_version(_FakeRollRepo(_ROLLS), "MNQ")
    # NULL -> value capture (the 2026-06-15 fix shape) changes the map.
    changed_value = await offset_map_version(
        _FakeRollRepo([_ROLLS[0], _roll(date(2026, 6, 15), "M", 26, 300.0)]), "MNQ"
    )
    assert base != changed_value
    # A new (real) roll changes the cumulative map for earlier contracts.
    new_roll = await offset_map_version(
        _FakeRollRepo(_ROLLS + [_roll(date(2026, 9, 14), "U", 26, 50.0)]), "MNQ"
    )
    assert base != new_roll


# --- compute_ematag_payload ----------------------------------------------


@pytest.mark.asyncio
async def test_fingerprint_stable_for_same_inputs():
    s = make_profile_settings(ticker="MNQ")
    fp1, _ = await compute_ematag_payload(s, "MNQ", _FakeRollRepo(_ROLLS))
    fp2, _ = await compute_ematag_payload(s, "MNQ", _FakeRollRepo(_ROLLS))
    assert fp1 == fp2


@pytest.mark.asyncio
async def test_fingerprint_flips_on_detector_change_and_on_offset_change():
    s = make_profile_settings(ticker="MNQ")
    base_fp, base_payload = await compute_ematag_payload(s, "MNQ", _FakeRollRepo(_ROLLS))

    s.qualification.alert_types.ematag.slope_pts = 99.0
    slope_fp, _ = await compute_ematag_payload(s, "MNQ", _FakeRollRepo(_ROLLS))
    assert slope_fp != base_fp

    # Offset map change alone (config unchanged) flips the fingerprint.
    s2 = make_profile_settings(ticker="MNQ")
    off_fp, _ = await compute_ematag_payload(
        s2, "MNQ", _FakeRollRepo([_ROLLS[0], _roll(date(2026, 6, 15), "M", 26, 305.0)])
    )
    assert off_fp != base_fp
    assert base_payload["detector_version"] == EMATAG_DETECTOR_VERSION


# --- build_causes ---------------------------------------------------------


def _payload(detector_overrides=None, regime_overrides=None, offset="v0", version=1):
    detector = {
        "slope_pts": 50.0,
        "slope_lookback_bars": 6,
        "tag_dist": 20.0,
        "ema8_slope_tol": 10.0,
        "steep_slope_pts": 80.0,
        "cooldown_min": 60.0,
        "regime_gate": {
            "enabled": False,
            "sma_timeframe": "4h",
            "sma_period": 200,
            "slope_lookback_bars": 12,
            "min_slope_pts": 60.0,
        },
    }
    if detector_overrides:
        detector.update(detector_overrides)
    if regime_overrides:
        detector["regime_gate"].update(regime_overrides)
    return {
        "ticker": "MNQ",
        "detector": detector,
        "offset_map_version": offset,
        "detector_version": version,
    }


def test_build_causes_empty_when_identical():
    assert build_causes(_payload(), _payload()) == []


def test_build_causes_detector_setting_carries_dotted_path():
    # changed slope_pts 50 -> 70
    causes = build_causes(_payload(), _payload(detector_overrides={"slope_pts": 70.0}))
    assert len(causes) == 1
    c = causes[0]
    assert c["kind"] == "profile_setting"
    assert c["path"] == "qualification.alert_types.ematag.slope_pts"
    assert c["primed"] == 50.0 and c["current"] == 70.0


def test_build_causes_regime_gate_dotted_path():
    causes = build_causes(_payload(), _payload(regime_overrides={"min_slope_pts": 30.0}))
    assert len(causes) == 1
    assert causes[0]["path"] == "qualification.alert_types.ematag.regime_gate.min_slope_pts"


def test_build_causes_rollover_and_code_are_not_profile_settings():
    rollover = build_causes(_payload(), _payload(offset="v1"))
    assert [c["kind"] for c in rollover] == ["rollover_offsets"]
    assert "path" not in rollover[0]

    code = build_causes(_payload(), _payload(version=2))
    assert [c["kind"] for c in code] == ["detector_code"]
