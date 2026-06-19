"""EMATAG prime fingerprint + cause attribution.

A primed EMATAG backfill batch is valid for a backtest run iff its fingerprint
matches the run's resolved settings AND its window covers the run (`run ⊆ batch`).
The fingerprint covers everything that changes which alerts the detector emits:
the detector config, the rollover offset-map version (primed prices are
back-adjusted), and the detector code version.

`compute_ematag_payload` returns the fingerprint plus the full payload (stored as
backfill_history.config_detail). `build_causes` diffs a stored payload against the
current one to say WHICH input changed — a profile setting (with its dotted path),
the rollover table, or the detector code.

Design: plans/ematag-backtest-prime-guard.md
"""

from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import cast

from repositories.contract_rollovers import ContractRolloverRepository
from schemas.trading_profiles import ProfileSettings
from subscribers.ematag_detector_subscriber import EMATAG_DETECTOR_VERSION

# Detector leaf -> (dotted path under qualification.alert_types.ematag, human label).
# Drives both the fingerprint and the cause attribution, so the modal can name the
# exact profile setting that moved.
_DETECTOR_FIELDS: dict[str, tuple[str, str]] = {
    "slope_pts": ("slope_pts", "Hard-trend slope (pts)"),
    "slope_lookback_bars": ("slope_lookback_bars", "Slope lookback (bars)"),
    "tag_dist": ("tag_dist", "Tag distance (pts)"),
    "ema8_slope_tol": ("ema8_slope_tol", "8-EMA slope tolerance"),
    "steep_slope_pts": ("steep_slope_pts", "Steep auto-switch (pts)"),
    "cooldown_min": ("cooldown_min", "Cooldown (min)"),
}
_REGIME_FIELDS: dict[str, tuple[str, str]] = {
    "enabled": ("regime_gate.enabled", "Regime gate enabled"),
    "sma_timeframe": ("regime_gate.sma_timeframe", "Regime SMA timeframe"),
    "sma_period": ("regime_gate.sma_period", "Regime SMA period"),
    "slope_lookback_bars": ("regime_gate.slope_lookback_bars", "Regime slope lookback (bars)"),
    "min_slope_pts": ("regime_gate.min_slope_pts", "Regime min slope (pts)"),
}

_PATH_PREFIX = "qualification.alert_types.ematag."


def _canon(obj: object) -> str:
    # default=str -> dates/Decimal serialize stably; sort_keys -> order-independent.
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


async def offset_map_version(repo: ContractRolloverRepository, ticker: str) -> str:
    """Hash of exactly the rows that determine PriceFetchService._load_offset_map.

    Mirrors that method's inputs: NOT-NULL-offset rolls for the ticker, in
    roll_date order, projected to (roll_date, expiry_month, expiry_year,
    offset_points). Flips on a new roll, a NULL->value capture, a value change, or
    a reorder. A roll AFTER the primed window also flips it (a global
    re-back-adjustment) — conservative on purpose: never serve a prime whose
    continuous frame the rollover table has since moved. `expiration_date` is
    excluded (it only drives blackout dates, not the offset map).
    """
    schedule = await repo.get_roll_schedule(ticker)  # ORDER BY roll_date ASC
    rows: list[list[object]] = []
    for r in schedule:
        if r["offset_points"] is None:
            continue
        rows.append(
            [
                cast(date, r["roll_date"]).isoformat(),
                str(r["expiry_month"]).strip(),
                cast(int, r["expiry_year"]),
                str(r["offset_points"]),  # Decimal -> str: no float drift
            ]
        )
    return hashlib.sha256(_canon(rows).encode()).hexdigest()[:16]


def _detector_dict(settings: ProfileSettings) -> dict[str, object]:
    # ALLOWLIST the detection-affecting fields only. Deliberately NOT a full
    # model_dump of the ematag node: exit_settings / closes_* / enabled don't
    # change WHICH alerts the detector emits, so they must not invalidate a prime.
    ema = settings.qualification.alert_types.ematag
    detector: dict[str, object] = {k: getattr(ema, k) for k in _DETECTOR_FIELDS}
    detector["regime_gate"] = {k: getattr(ema.regime_gate, k) for k in _REGIME_FIELDS}
    return detector


async def compute_ematag_payload(
    settings: ProfileSettings, ticker: str, repo: ContractRolloverRepository
) -> tuple[str, dict[str, object]]:
    """Return (fingerprint, payload). The full payload is stored as
    backfill_history.config_detail so the guard can attribute the cause."""
    payload: dict[str, object] = {
        "ticker": ticker,
        "detector": _detector_dict(settings),
        "offset_map_version": await offset_map_version(repo, ticker),
        "detector_version": EMATAG_DETECTOR_VERSION,
    }
    fingerprint = hashlib.sha256(_canon(payload).encode()).hexdigest()[:16]
    return fingerprint, payload


def _as_dict(value: object) -> dict[str, object]:
    return cast("dict[str, object]", value) if isinstance(value, dict) else {}


def build_causes(primed: dict[str, object], current: dict[str, object]) -> list[dict[str, object]]:
    """Component-by-component compare -> the 409's `causes[]`. Each profile-setting
    cause carries the EXACT dotted path so the operator knows what to look at."""
    causes: list[dict[str, object]] = []
    p_det = _as_dict(primed.get("detector"))
    c_det = _as_dict(current.get("detector"))

    for key, (sub, label) in _DETECTOR_FIELDS.items():
        if p_det.get(key) != c_det.get(key):
            causes.append(
                {
                    "kind": "profile_setting",
                    "path": _PATH_PREFIX + sub,
                    "label": label,
                    "primed": p_det.get(key),
                    "current": c_det.get(key),
                }
            )

    p_rg = _as_dict(p_det.get("regime_gate"))
    c_rg = _as_dict(c_det.get("regime_gate"))
    for key, (sub, label) in _REGIME_FIELDS.items():
        if p_rg.get(key) != c_rg.get(key):
            causes.append(
                {
                    "kind": "profile_setting",
                    "path": _PATH_PREFIX + sub,
                    "label": label,
                    "primed": p_rg.get(key),
                    "current": c_rg.get(key),
                }
            )

    if primed.get("offset_map_version") != current.get("offset_map_version"):
        causes.append(
            {
                "kind": "rollover_offsets",
                "label": "Contract rollover offsets changed (re-prime to pick up corrected prices)",
            }
        )

    if primed.get("detector_version") != current.get("detector_version"):
        causes.append(
            {
                "kind": "detector_code",
                "label": (
                    f"EMATAG detector logic updated "
                    f"(v{primed.get('detector_version')} → v{current.get('detector_version')})"
                ),
            }
        )

    return causes
