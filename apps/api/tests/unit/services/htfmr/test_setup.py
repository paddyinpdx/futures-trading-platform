"""Unit tests for HTFMR setup builder + filter pipeline.

Covers:
  - SyntheticZone math (bearish + bullish, edge cases).
  - Side filter (LRCTAG upper-only, HTFPVTSWP both).
  - Slope-WT filter (LRCTAG-only, with-trend gate).
  - PendingHTFMRSetup wiring (TP2 multiplier resolution, expiry).
"""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

import pytest

from schemas.trading_profiles import (
    HTFMRSettings,
    HTFMRSourceSettings,
    HTFMRSourcesSettings,
    HTFMRZoneSettings,
)
from services.htfmr.setup import (
    SetupFilterReason,
    build_setup_from_alert,
    compute_synthetic_zone,
)


def _alert_ts() -> datetime:
    return datetime(2026, 5, 29, 14, 0, 0, tzinfo=timezone.utc)


def _settings(zone_width: float = 50.0, near_offset: float = 5.0) -> HTFMRSettings:
    return HTFMRSettings(
        enabled=True,
        sources=HTFMRSourcesSettings(),
        zone=HTFMRZoneSettings(width_pts=zone_width, near_offset_pts=near_offset),
        window_hr=24.0,
        fvg_overlap_lookback_hr=2.0,
        source_dedup_window_min=180.0,
    )


class TestSyntheticZone:
    def test_bearish_zone(self):
        z = compute_synthetic_zone(
            alert_price=30000.0, direction="bearish", width=50.0, near_offset=5.0
        )
        assert z.near_edge == pytest.approx(29995.0)
        assert z.far_edge == pytest.approx(30045.0)
        assert z.width == 50.0
        assert z.near_offset == 5.0

    def test_bullish_zone(self):
        z = compute_synthetic_zone(
            alert_price=29812.0, direction="bullish", width=50.0, near_offset=5.0
        )
        assert z.near_edge == pytest.approx(29817.0)
        assert z.far_edge == pytest.approx(29767.0)

    def test_zero_near_offset(self):
        z = compute_synthetic_zone(
            alert_price=30000.0, direction="bearish", width=50.0, near_offset=0.0
        )
        assert z.near_edge == pytest.approx(30000.0)
        assert z.far_edge == pytest.approx(30050.0)

    def test_zone_schema_rejects_offset_ge_width(self):
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            HTFMRZoneSettings(width_pts=10, near_offset_pts=10)
        with pytest.raises(ValidationError):
            HTFMRZoneSettings(width_pts=10, near_offset_pts=15)


class TestSideFilter:
    def test_lrctag_upper_default_allowed(self):
        st = _settings()
        st.sources.lrctag = HTFMRSourceSettings(
            enabled=True,
            sides=["upper"],
            require_slope_with_trend=False,
            tp1_pts=120.0,
            tp2_pts=240.0,
            sl_pad_pts=60.0,
        )
        setup, reason = build_setup_from_alert(
            alert_id=uuid4(),
            origin_source="LRCTAG",
            ticker="MNQ",
            direction="bearish",
            alert_price=30000.0,
            alert_ts=_alert_ts(),
            side="upper",
            slope_dir="bull",
            htfmr_settings=st,
            source_cfg=st.sources.lrctag,
        )
        assert setup is not None and reason is None
        assert setup.tp1_pts == 120.0
        assert setup.tp2_pts == 240.0
        assert setup.sl_pad_pts == 60.0

    def test_lrctag_lower_rejected_by_default(self):
        st = _settings()
        # Default LRCTAG cfg only allows upper.
        setup, reason = build_setup_from_alert(
            alert_id=uuid4(),
            origin_source="LRCTAG",
            ticker="MNQ",
            direction="bullish",
            alert_price=30000.0,
            alert_ts=_alert_ts(),
            side="lower",
            slope_dir="bear",
            htfmr_settings=st,
            source_cfg=st.sources.lrctag,
        )
        assert setup is None
        assert reason == SetupFilterReason.DISALLOWED_SIDE

    def test_htfpvtswp_both_sides_allowed(self):
        st = _settings()
        for side, direction in [("upper", "bearish"), ("lower", "bullish")]:
            setup, reason = build_setup_from_alert(
                alert_id=uuid4(),
                origin_source="HTFPVTSWP",
                ticker="MNQ",
                direction=direction,
                alert_price=30000.0,
                alert_ts=_alert_ts(),
                side=side,
                slope_dir=None,
                htfmr_settings=st,
                source_cfg=st.sources.htfpvtswp,
            )
            assert setup is not None, f"side={side} should pass"
            assert reason is None


class TestSlopeFilter:
    def test_lrctag_upper_requires_bull_slope(self):
        st = _settings()
        st.sources.lrctag = HTFMRSourceSettings(
            enabled=True,
            sides=["upper"],
            require_slope_with_trend=True,
            tp1_pts=120.0,
            tp2_pts=240.0,
            sl_pad_pts=60.0,
        )
        # bull slope passes
        setup, reason = build_setup_from_alert(
            alert_id=uuid4(),
            origin_source="LRCTAG",
            ticker="MNQ",
            direction="bearish",
            alert_price=30000.0,
            alert_ts=_alert_ts(),
            side="upper",
            slope_dir="bull",
            htfmr_settings=st,
            source_cfg=st.sources.lrctag,
        )
        assert setup is not None

        # bear slope (against trend) blocked
        setup, reason = build_setup_from_alert(
            alert_id=uuid4(),
            origin_source="LRCTAG",
            ticker="MNQ",
            direction="bearish",
            alert_price=30000.0,
            alert_ts=_alert_ts(),
            side="upper",
            slope_dir="bear",
            htfmr_settings=st,
            source_cfg=st.sources.lrctag,
        )
        assert setup is None
        assert reason == SetupFilterReason.SLOPE_AGAINST_TREND

        # flat slope blocked
        setup, reason = build_setup_from_alert(
            alert_id=uuid4(),
            origin_source="LRCTAG",
            ticker="MNQ",
            direction="bearish",
            alert_price=30000.0,
            alert_ts=_alert_ts(),
            side="upper",
            slope_dir="flat",
            htfmr_settings=st,
            source_cfg=st.sources.lrctag,
        )
        assert setup is None
        assert reason == SetupFilterReason.SLOPE_FLAT

    def test_htfpvtswp_ignores_slope_gate(self):
        # HTFPVTSWP has no slope_dir on its payload; require_slope_with_trend
        # on htfpvtswp config should be a no-op.
        st = _settings()
        st.sources.htfpvtswp = HTFMRSourceSettings(
            enabled=True,
            sides=["upper", "lower"],
            require_slope_with_trend=True,  # would block LRCTAG with no slope
            tp1_pts=150.0,
            tp2_pts=300.0,
            sl_pad_pts=40.0,
        )
        setup, reason = build_setup_from_alert(
            alert_id=uuid4(),
            origin_source="HTFPVTSWP",
            ticker="MNQ",
            direction="bearish",
            alert_price=30000.0,
            alert_ts=_alert_ts(),
            side="upper",
            slope_dir=None,
            htfmr_settings=st,
            source_cfg=st.sources.htfpvtswp,
        )
        assert setup is not None and reason is None


class TestSetupConstruction:
    def test_tp_pts_carry_through(self):
        st = _settings()
        st.sources.htfpvtswp = HTFMRSourceSettings(
            enabled=True,
            sides=["upper"],
            require_slope_with_trend=False,
            tp1_pts=150.0,
            tp2_pts=300.0,
            sl_pad_pts=40.0,
        )
        setup, _ = build_setup_from_alert(
            alert_id=uuid4(),
            origin_source="HTFPVTSWP",
            ticker="MNQ",
            direction="bearish",
            alert_price=30000.0,
            alert_ts=_alert_ts(),
            side="upper",
            slope_dir=None,
            htfmr_settings=st,
            source_cfg=st.sources.htfpvtswp,
        )
        assert setup is not None
        assert setup.tp1_pts == pytest.approx(150.0)
        assert setup.tp2_pts == pytest.approx(300.0)

    def test_expiry_uses_window_hr(self):
        from datetime import timedelta

        st = _settings()
        setup, _ = build_setup_from_alert(
            alert_id=uuid4(),
            origin_source="HTFPVTSWP",
            ticker="MNQ",
            direction="bearish",
            alert_price=30000.0,
            alert_ts=_alert_ts(),
            side="upper",
            slope_dir=None,
            htfmr_settings=st,
            source_cfg=st.sources.htfpvtswp,
        )
        assert setup is not None
        assert setup.expires_at == _alert_ts() + timedelta(hours=24)

    def test_missing_direction_rejected(self):
        st = _settings()
        setup, reason = build_setup_from_alert(
            alert_id=uuid4(),
            origin_source="LRCTAG",
            ticker="MNQ",
            direction=None,
            alert_price=30000.0,
            alert_ts=_alert_ts(),
            side="upper",
            slope_dir="bull",
            htfmr_settings=st,
            source_cfg=st.sources.lrctag,
        )
        assert setup is None
        assert reason == SetupFilterReason.NO_DIRECTION
