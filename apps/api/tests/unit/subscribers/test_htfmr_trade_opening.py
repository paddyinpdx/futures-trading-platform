"""Unit tests for `TradeOpeningSubscriber` HTFMR branch.

This is the highest-risk untested area per the test audit. The branch
must:

  1. Bypass the `TTS_ONLY_SOURCES` gate when `event.metadata.htfmr` is
     present (LRCTAG and HTFPVTSWP are in TTS_ONLY_SOURCES; the gate
     would otherwise refuse to open the trade with "tts_only").
  2. Build `effective_exit_settings` by `model_copy`ing the profile's
     `management.exit_settings`, overriding only:
       - `stop_loss.initial` ← `metadata.htfmr.sl_initial_pts`
       - `stop_loss.atr_scale` ← None (zone anchoring supersedes ATR)
       - `take_profit.fixed_twotp` ← FixedTwoTpSettings from HTFMR's own
         `metadata.htfmr.tp1_pts` / `tp2_pts` (per-source, independent of
         the profile's take_profit)
       - `take_profit.key_level` ← None
       - `take_profit.remainder` ← None
     and inheriting EVERYTHING ELSE verbatim — `stop_loss.tighter`,
     `stop_loss.stop_on_tp_points`, `take_profit.fallback_pts`,
     `take_profit.min_level_distance_points`, `time_based.*` —
     because per user policy "all exit settings should apply unless
     explicitly overridden by a more specialized setting".

Tests use real Pydantic models for ProfileSettings. The engine is mocked
because it's a downstream collaborator: this unit tests the
subscriber's RESOLUTION of exit_settings + dispatch, not the engine's
trade-creation logic (which is covered by the integration test +
trade_service unit tests).
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from events.types import TradeAlertQualifiedEvent
from schemas.trading_profiles import (
    AlertTypesSettings,
    AtrScaleConfig,
    ExitSettings,
    FixedTwoTpSettings,
    FVGREVAlertTypeConfig,
    HTFMRSettings,
    KeyLevelSettings,
    ManagementSettings,
    PositionSettings,
    ProfileSettings,
    QualificationSettings,
    RemainderSettings,
    StaleTradeBESettings,
    StopLossSettings,
    TakeProfitSettings,
    TighterStopSettings,
    TimeBasedExitSettings,
)
from subscribers.alert_subscriber import TradeOpeningSubscriber


# ---------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------


def _profile_with_exit_settings(exit_settings: ExitSettings) -> ProfileSettings:
    """Wrap a custom ExitSettings in an otherwise-minimal valid profile.

    HTFMR is enabled so the at-least-one-pathway validator passes
    without FVGREV needing to be on.
    """
    return ProfileSettings(
        position=PositionSettings(ticker="MNQ", quantity=2),
        qualification=QualificationSettings(
            alert_types=AlertTypesSettings(
                fvgrev=FVGREVAlertTypeConfig(enabled=False),
            )
        ),
        management=ManagementSettings(
            exit_settings=exit_settings,
            max_open_contracts_rth=2,
        ),
        htfmr=HTFMRSettings(enabled=True),
    )


def _fixed_twotp_profile(tp1_pts: float = 100.0, tp2_pts: float = 100.0) -> ProfileSettings:
    """Profile with fixed_twotp TP — FVGREV's shape. HTFMR ignores this and
    uses its own metadata tp1/tp2; kept here to verify that independence."""
    return _profile_with_exit_settings(
        ExitSettings(
            stop_loss=StopLossSettings(initial=30.0),
            take_profit=TakeProfitSettings(
                fixed_twotp=FixedTwoTpSettings(
                    enabled=True,
                    tp1_pts=tp1_pts,
                    tp1_qty=1,
                    tp2_pts=tp2_pts,
                    tp2_qty=1,
                ),
            ),
        )
    )


def _kl_tp_profile(fallback_pts: float = 100.0) -> ProfileSettings:
    """Profile with KL TP (not fixed_twotp). HTFMR ignores the profile TP
    entirely and builds its own fixed_twotp from metadata."""
    return _profile_with_exit_settings(
        ExitSettings(
            stop_loss=StopLossSettings(initial=30.0),
            take_profit=TakeProfitSettings(
                key_level=KeyLevelSettings(
                    enabled=True,
                    max_targets=1,
                    distribution=[100],
                    min_target_spacing=15.0,
                ),
                fallback_pts=fallback_pts,
                min_level_distance_points=20.0,
            ),
        )
    )


def _profile_with_full_exit_settings() -> ProfileSettings:
    """Profile with EVERY exit_settings sub-field populated — useful
    for the inheritance test that verifies model_copy preserves
    everything HTFMR doesn't explicitly override."""
    return _profile_with_exit_settings(
        ExitSettings(
            stop_loss=StopLossSettings(
                initial=30.0,
                tighter=TighterStopSettings(
                    enabled=True,
                    stop_points=5.0,
                    trigger_points=25.0,
                ),
                stop_on_tp_points=0.0,  # move-to-BE on first TP
                atr_scale=AtrScaleConfig(factor=2.0, period=14, min_bars=6),
            ),
            take_profit=TakeProfitSettings(
                fixed_twotp=FixedTwoTpSettings(
                    enabled=True,
                    tp1_pts=100.0,
                    tp1_qty=1,
                    tp2_pts=100.0,
                    tp2_qty=1,
                ),
                fallback_pts=80.0,
                min_level_distance_points=20.0,
            ),
            time_based=TimeBasedExitSettings(
                enabled=True,
                stale_trade_be=StaleTradeBESettings(
                    enabled=True,
                    minutes=60.0,
                    session="on",
                    min_profit_points=35.0,
                ),
            ),
        )
    )


def _make_htfmr_event(
    *,
    source: str = "LRCTAG",
    direction: str = "bearish",
    price: float = 30000.0,
    sl_initial_pts: float = 100.0,
    tp1_pts: float = 120.0,
    tp2_pts: float = 240.0,
) -> TradeAlertQualifiedEvent:
    """Build a TradeAlertQualifiedEvent shaped like one
    `HTFMRTriggerMonitor._fire_trigger` would publish."""
    metadata = {
        "htfmr": {
            "origin_source": source,
            "origin_alert_id": str(uuid4()),
            "alert_price": 30000.0,
            "alert_ts": "2026-05-30T14:00:00+00:00",
            "side": "upper" if direction == "bearish" else "lower",
            "slope_dir": "bull" if direction == "bearish" else "bear",
            "near_edge": 29995.0 if direction == "bearish" else 30005.0,
            "far_edge": 30045.0 if direction == "bearish" else 29955.0,
            "zone_width": 50.0,
            "near_offset": 5.0,
            "sl_price": 30095.0 if direction == "bearish" else 29915.0,
            "sl_initial_pts": sl_initial_pts,
            "sl_pad_pts": 60.0,
            "tp1_pts": tp1_pts,
            "tp2_pts": tp2_pts,
            "trigger_bar_ts": "2026-05-30T14:30:00+00:00",
        }
    }
    return TradeAlertQualifiedEvent(
        alert_id=str(uuid4()),
        ticker="MNQ",
        source=source,
        message=f"{source}→trade|MNQ|{direction}|{price:.2f}",
        direction=direction,
        price=price,
        icons="↺",
        timestamp=datetime(2026, 5, 30, 14, 30, 0, tzinfo=timezone.utc),
        trade_alert_qualification_id=str(uuid4()),
        qualification_details={"action": "trade", "tags": ["htfmr"]},
        qualification_tags=["htfmr"],
        metadata=metadata,  # type: ignore[arg-type]
    )


def _make_subscriber(
    profile: ProfileSettings, engine=None
) -> tuple[TradeOpeningSubscriber, MagicMock]:
    """Build a TradeOpeningSubscriber with mocked engine + cfg service
    returning the real profile. Returns (subscriber, engine_mock) so
    tests can assert on what the engine was called with."""
    cfg = MagicMock()
    cfg.get_profile_settings = AsyncMock(return_value=profile)
    cfg.get_htfmr_settings = AsyncMock(return_value=profile.htfmr)

    if engine is None:
        engine = AsyncMock()
        engine.create_market_order_for_trade_alert = AsyncMock(
            return_value={"action": "opened", "trade_id": str(uuid4()), "trade": {}}
        )

    sub = TradeOpeningSubscriber(
        get_trading_engine=lambda: engine,
        get_profile_config_service=lambda: cfg,
        get_db_pool=lambda: None,  # happy path doesn't touch DB
    )
    return sub, engine


def _resolved_exit_settings(engine_mock: MagicMock) -> ExitSettings:
    """Pull the ExitSettings the subscriber passed to the engine."""
    call = engine_mock.create_market_order_for_trade_alert.call_args
    assert call is not None, "engine.create_market_order_for_trade_alert was not called"
    result = call.kwargs["exit_settings_config"]
    assert isinstance(result, ExitSettings)
    return result


# ---------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------


class TestTTSOnlyBypass:
    """LRCTAG and HTFPVTSWP are in `TTS_ONLY_SOURCES`. Without the HTFMR
    metadata bypass, the subscriber refuses to open the trade with
    `action='skip', reason='tts_only'`. This was the second "identical
    results" bug — triggers fired but trades never opened."""

    @pytest.mark.asyncio
    async def test_lrctag_with_htfmr_metadata_opens_trade(self) -> None:
        sub, engine = _make_subscriber(_fixed_twotp_profile())
        event = _make_htfmr_event(source="LRCTAG")

        result = await sub.handle(event)

        # If the TTS-only bypass weren't working, this would return
        # action='skip' with reason='tts_only' and the engine would
        # never be called.
        assert result["action"] == "opened"
        engine.create_market_order_for_trade_alert.assert_called_once()

    @pytest.mark.asyncio
    async def test_htfpvtswp_with_htfmr_metadata_opens_trade(self) -> None:
        sub, engine = _make_subscriber(_fixed_twotp_profile())
        event = _make_htfmr_event(source="HTFPVTSWP")

        result = await sub.handle(event)

        assert result["action"] == "opened"
        engine.create_market_order_for_trade_alert.assert_called_once()

    @pytest.mark.asyncio
    async def test_lrctag_without_htfmr_metadata_is_blocked(self) -> None:
        """The metadata-htfmr bypass MUST NOT be triggered by mere
        source==LRCTAG. Without the htfmr key in metadata, the
        TTS_ONLY_SOURCES gate fires and the trade is skipped."""
        sub, engine = _make_subscriber(_fixed_twotp_profile())
        event = _make_htfmr_event(source="LRCTAG")
        # Strip the htfmr key — emulate a hypothetical LRCTAG event
        # that didn't come from HTFMRTriggerMonitor.
        event.metadata = {}

        result = await sub.handle(event)

        assert result["action"] == "skip"
        assert result["reason"] == "tts_only"
        engine.create_market_order_for_trade_alert.assert_not_called()

    @pytest.mark.asyncio
    async def test_lrctag_with_metadata_htfmr_none_is_blocked(self) -> None:
        """`metadata.htfmr is None` must not bypass the gate (the check
        is `is not None`)."""
        sub, engine = _make_subscriber(_fixed_twotp_profile())
        event = _make_htfmr_event(source="LRCTAG")
        event.metadata = {"htfmr": None}  # type: ignore[assignment]

        result = await sub.handle(event)

        assert result["action"] == "skip"
        assert result["reason"] == "tts_only"


class TestStopLossOverrides:
    """The HTFMR branch overrides `stop_loss.initial` (with the
    zone-anchored value from metadata) and `stop_loss.atr_scale` (to
    None — zone anchoring is incompatible with ATR scaling).
    Everything else on `StopLossSettings` MUST carry through."""

    @pytest.mark.asyncio
    async def test_stop_loss_initial_taken_from_metadata(self) -> None:
        sub, engine = _make_subscriber(_fixed_twotp_profile())
        event = _make_htfmr_event(sl_initial_pts=123.5)

        await sub.handle(event)

        exit_settings = _resolved_exit_settings(engine)
        assert exit_settings.stop_loss is not None
        assert exit_settings.stop_loss.initial == 123.5

    @pytest.mark.asyncio
    async def test_stop_loss_atr_scale_overridden_to_none(self) -> None:
        """Profile may have an ATR-scaled stop, but HTFMR's zone
        anchoring supersedes it. The override must explicitly null
        atr_scale so the trade engine doesn't double-process."""
        sub, engine = _make_subscriber(_profile_with_full_exit_settings())
        event = _make_htfmr_event(sl_initial_pts=100.0)

        await sub.handle(event)

        exit_settings = _resolved_exit_settings(engine)
        assert exit_settings.stop_loss is not None
        assert exit_settings.stop_loss.atr_scale is None

    @pytest.mark.asyncio
    async def test_tighter_stop_carries_through(self) -> None:
        """The "move stop closer when profit ≥ N pts" rule is a
        profile-level setting that HTFMR trades should inherit."""
        sub, engine = _make_subscriber(_profile_with_full_exit_settings())
        event = _make_htfmr_event()

        await sub.handle(event)

        exit_settings = _resolved_exit_settings(engine)
        assert exit_settings.stop_loss is not None
        tighter = exit_settings.stop_loss.tighter
        assert tighter is not None
        assert tighter.enabled is True
        assert tighter.stop_points == 5.0
        assert tighter.trigger_points == 25.0

    @pytest.mark.asyncio
    async def test_stop_on_tp_points_carries_through(self) -> None:
        """`stop_on_tp_points` = "move stop to N pts against entry when
        first TP fills". HTFMR should inherit this verbatim."""
        sub, engine = _make_subscriber(_profile_with_full_exit_settings())
        event = _make_htfmr_event()

        await sub.handle(event)

        exit_settings = _resolved_exit_settings(engine)
        assert exit_settings.stop_loss is not None
        assert exit_settings.stop_loss.stop_on_tp_points == 0.0  # move-to-BE


class TestTakeProfitOverrides:
    """HTFMR sets `take_profit.fixed_twotp` from its own `tp1_pts`/`tp2_pts`
    in metadata (independent of the profile's take_profit), nulls `key_level`
    and `remainder` (fixed_twotp is mutex with KL), and inherits all other
    tp fields."""

    @pytest.mark.asyncio
    async def test_fixed_twotp_from_metadata(self) -> None:
        """HTFMR's metadata tp1_pts/tp2_pts become the fixed_twotp targets
        verbatim, regardless of the profile's fixed_twotp values."""
        sub, engine = _make_subscriber(_fixed_twotp_profile(tp1_pts=100.0, tp2_pts=100.0))
        event = _make_htfmr_event(tp1_pts=150.0, tp2_pts=300.0)

        await sub.handle(event)

        exit_settings = _resolved_exit_settings(engine)
        assert exit_settings.take_profit is not None
        ft = exit_settings.take_profit.fixed_twotp
        assert ft is not None
        assert ft.enabled is True
        assert ft.tp1_pts == pytest.approx(150.0)
        assert ft.tp2_pts == pytest.approx(300.0)
        assert ft.tp1_qty == 1
        assert ft.tp2_qty == 1

    @pytest.mark.asyncio
    async def test_fixed_twotp_independent_of_profile_tp(self) -> None:
        """A different profile fixed_twotp does not change HTFMR's TP —
        the targets come from metadata, not the profile."""
        sub, engine = _make_subscriber(_fixed_twotp_profile(tp1_pts=80.0, tp2_pts=120.0))
        event = _make_htfmr_event(tp1_pts=120.0, tp2_pts=260.0)

        await sub.handle(event)

        exit_settings = _resolved_exit_settings(engine)
        assert exit_settings.take_profit is not None
        ft = exit_settings.take_profit.fixed_twotp
        assert ft is not None
        assert ft.tp1_pts == pytest.approx(120.0)
        assert ft.tp2_pts == pytest.approx(260.0)

    @pytest.mark.asyncio
    async def test_kl_profile_still_gets_metadata_tp(self) -> None:
        """Even when the profile uses KL TP (not fixed_twotp), HTFMR builds
        its own fixed_twotp from metadata — it never rides the profile TP."""
        sub, engine = _make_subscriber(_kl_tp_profile(fallback_pts=80.0))
        event = _make_htfmr_event(tp1_pts=150.0, tp2_pts=300.0)

        await sub.handle(event)

        exit_settings = _resolved_exit_settings(engine)
        assert exit_settings.take_profit is not None
        ft = exit_settings.take_profit.fixed_twotp
        assert ft is not None
        assert ft.enabled is True
        assert ft.tp1_pts == pytest.approx(150.0)
        assert ft.tp2_pts == pytest.approx(300.0)

    @pytest.mark.asyncio
    async def test_key_level_nullified(self) -> None:
        """fixed_twotp and key_level are MUTUALLY EXCLUSIVE per the
        schema validator. HTFMR enabling fixed_twotp means key_level
        must be set to None."""
        sub, engine = _make_subscriber(_kl_tp_profile())
        event = _make_htfmr_event()

        await sub.handle(event)

        exit_settings = _resolved_exit_settings(engine)
        assert exit_settings.take_profit is not None
        assert exit_settings.take_profit.key_level is None

    @pytest.mark.asyncio
    async def test_remainder_nullified(self) -> None:
        """Remainder is a KL-companion mechanism (close residual qty
        after KL TP fills). With fixed_twotp filling both slots,
        remainder is unused → must be None."""
        # Build a profile with a remainder TP for the test.
        profile = _profile_with_exit_settings(
            ExitSettings(
                stop_loss=StopLossSettings(initial=30.0),
                take_profit=TakeProfitSettings(
                    remainder=RemainderSettings(enabled=True, points=40.0),
                    fallback_pts=100.0,
                ),
            )
        )
        sub, engine = _make_subscriber(profile)
        event = _make_htfmr_event()

        await sub.handle(event)

        exit_settings = _resolved_exit_settings(engine)
        assert exit_settings.take_profit is not None
        assert exit_settings.take_profit.remainder is None

    @pytest.mark.asyncio
    async def test_fallback_pts_inherits_from_profile(self) -> None:
        """`fallback_pts` and `min_level_distance_points` aren't
        actively used when fixed_twotp is enabled, but they must still
        be inherited from the profile (model_copy semantics)."""
        sub, engine = _make_subscriber(_profile_with_full_exit_settings())
        event = _make_htfmr_event()

        await sub.handle(event)

        exit_settings = _resolved_exit_settings(engine)
        assert exit_settings.take_profit is not None
        assert exit_settings.take_profit.fallback_pts == 80.0
        assert exit_settings.take_profit.min_level_distance_points == 20.0


class TestTimeBasedInheritance:
    """`time_based` (early adverse exit + stale_trade_be) is at the
    profile-level and must carry through to HTFMR trades verbatim — the
    user's policy is "all exit settings apply unless overridden by a
    specialized HTFMR knob, and there's no HTFMR-specific time_based
    override."""

    @pytest.mark.asyncio
    async def test_time_based_stale_trade_be_inherited(self) -> None:
        sub, engine = _make_subscriber(_profile_with_full_exit_settings())
        event = _make_htfmr_event()

        await sub.handle(event)

        exit_settings = _resolved_exit_settings(engine)
        assert exit_settings.time_based is not None
        assert exit_settings.time_based.enabled is True
        stb = exit_settings.time_based.stale_trade_be
        assert stb is not None
        assert stb.enabled is True
        assert stb.minutes == 60.0
        assert stb.session == "on"
        assert stb.min_profit_points == 35.0

    @pytest.mark.asyncio
    async def test_time_based_none_when_profile_none(self) -> None:
        """If profile omits time_based entirely, HTFMR's resolved
        exit_settings should also have time_based=None — no fabricated
        defaults."""
        sub, engine = _make_subscriber(_fixed_twotp_profile())  # no time_based
        event = _make_htfmr_event()

        await sub.handle(event)

        exit_settings = _resolved_exit_settings(engine)
        assert exit_settings.time_based is None


class TestEngineCallContract:
    """Verify the subscriber passes the right shape to the engine — not
    just exit_settings, but also position_config, time_context,
    backtest_run_id, qualification_id."""

    @pytest.mark.asyncio
    async def test_position_config_passed(self) -> None:
        sub, engine = _make_subscriber(_fixed_twotp_profile())
        event = _make_htfmr_event()

        await sub.handle(event)

        call = engine.create_market_order_for_trade_alert.call_args
        pos = call.kwargs["position_config"]
        assert pos.ticker == "MNQ"
        assert pos.quantity == 2

    @pytest.mark.asyncio
    async def test_qualification_id_passed_through(self) -> None:
        """The qualification UPSERTed by the trigger monitor must travel
        through the subscriber → engine so the trade row's
        `trade_alert_qualification_id` links back."""
        from uuid import UUID

        sub, engine = _make_subscriber(_fixed_twotp_profile())
        event = _make_htfmr_event()
        expected_qual_id = event.trade_alert_qualification_id

        await sub.handle(event)

        call = engine.create_market_order_for_trade_alert.call_args
        passed = call.kwargs["trade_alert_qualification_id"]
        assert isinstance(passed, UUID)
        assert str(passed) == expected_qual_id

    @pytest.mark.asyncio
    async def test_backtest_run_id_passed_through(self) -> None:
        """For BT runs, the trigger event carries backtest_run_id; the
        subscriber must thread it through so the resulting trade is
        scoped to the correct backtest."""
        sub, engine = _make_subscriber(_fixed_twotp_profile())
        event = _make_htfmr_event()
        bt_run_id = str(uuid4())
        event.backtest_run_id = bt_run_id

        await sub.handle(event)

        call = engine.create_market_order_for_trade_alert.call_args
        assert call.kwargs["backtest_run_id"] == bt_run_id

    @pytest.mark.asyncio
    async def test_time_context_passed_through(self) -> None:
        """time_context from the qualified event (captured from the
        bar-closing PriceUpdatedEvent in BT) must reach the engine so
        TradeService._create_trade can resolve historical prices."""
        sub, engine = _make_subscriber(_fixed_twotp_profile())
        event = _make_htfmr_event()
        sentinel_ctx = object()  # opaque — engine doesn't inspect it
        event.time_context = sentinel_ctx  # type: ignore[assignment]

        await sub.handle(event)

        call = engine.create_market_order_for_trade_alert.call_args
        assert call.kwargs["time_context"] is sentinel_ctx

    @pytest.mark.asyncio
    async def test_alert_source_preserved_as_origin(self) -> None:
        """The trade's source is the ORIGIN alert source (LRCTAG or
        HTFPVTSWP), not 'HTFMR'. The subscriber passes event.source
        through as-is to alert["source"], which becomes the trade's
        source attribution downstream."""
        sub, engine = _make_subscriber(_fixed_twotp_profile())
        event = _make_htfmr_event(source="HTFPVTSWP")

        await sub.handle(event)

        call = engine.create_market_order_for_trade_alert.call_args
        alert_dict = call.kwargs["alert"]
        assert alert_dict["source"] == "HTFPVTSWP"

    @pytest.mark.asyncio
    async def test_extra_exit_override_is_none_for_htfmr(self) -> None:
        """HTFMR uses model_copy for full settings — it must NOT also
        populate extra_exit_settings (which would be merged on top by
        trade_service). Setting both leads to double-merge bugs."""
        sub, engine = _make_subscriber(_fixed_twotp_profile())
        event = _make_htfmr_event()

        await sub.handle(event)

        call = engine.create_market_order_for_trade_alert.call_args
        assert call.kwargs["extra_exit_settings"] is None


class TestMetadataDefaults:
    """When the HTFMR metadata is missing fields (defensive — shouldn't
    happen in production, but the path must not crash), the resolver
    falls back to sane defaults."""

    @pytest.mark.asyncio
    async def test_missing_sl_initial_pts_falls_back(self) -> None:
        """`sl_initial_pts` should default to 60.0 if missing — the
        `metadata.htfmr.get('sl_initial_pts') or 60.0` fallback."""
        sub, engine = _make_subscriber(_fixed_twotp_profile())
        event = _make_htfmr_event()
        # Strip sl_initial_pts.
        event.metadata["htfmr"].pop("sl_initial_pts")  # type: ignore[index]

        await sub.handle(event)

        exit_settings = _resolved_exit_settings(engine)
        assert exit_settings.stop_loss is not None
        assert exit_settings.stop_loss.initial == 60.0

    @pytest.mark.asyncio
    async def test_missing_tp_pts_falls_back_to_default(self) -> None:
        """If `tp1_pts`/`tp2_pts` are missing from metadata, HTFMR defaults
        to 120/120 (tp2 falls back to tp1) rather than crashing."""
        sub, engine = _make_subscriber(_fixed_twotp_profile(tp1_pts=100, tp2_pts=100))
        event = _make_htfmr_event()
        event.metadata["htfmr"].pop("tp1_pts")  # type: ignore[index]
        event.metadata["htfmr"].pop("tp2_pts")  # type: ignore[index]

        await sub.handle(event)

        exit_settings = _resolved_exit_settings(engine)
        assert exit_settings.take_profit is not None
        ft = exit_settings.take_profit.fixed_twotp
        assert ft is not None
        assert ft.tp1_pts == pytest.approx(120.0)
        assert ft.tp2_pts == pytest.approx(120.0)


class TestFVGREVUnaffected:
    """The HTFMR branch must not regress FVGREV behavior. A FVGREV
    qualified event (no metadata.htfmr) must still flow through the
    legacy path with profile.exit_settings used as-is."""

    @pytest.mark.asyncio
    async def test_fvgrev_uses_profile_exit_settings_directly(self) -> None:
        """FVGREV should produce exit_settings_config that's
        ExactlyEqual to the profile's, without HTFMR-style overrides."""
        profile = _fixed_twotp_profile(tp1_pts=100.0, tp2_pts=100.0)
        # Enable FVGREV so the validator + qualifier accept this event.
        profile = profile.model_copy(
            update={
                "qualification": QualificationSettings(
                    alert_types=AlertTypesSettings(
                        fvgrev=FVGREVAlertTypeConfig(enabled=True),
                    )
                ),
            }
        )
        sub, engine = _make_subscriber(profile)

        event = TradeAlertQualifiedEvent(
            alert_id=str(uuid4()),
            ticker="MNQ",
            source="FVGREV",
            message="FVGREV|MNQ|bullish|30000",
            direction="bullish",
            price=30000.0,
            icons="⚡",
            timestamp=datetime(2026, 5, 30, 14, 30, 0, tzinfo=timezone.utc),
            trade_alert_qualification_id=str(uuid4()),
            qualification_details={"action": "trade", "tags": []},
            qualification_tags=[],
            metadata=None,  # crucial: no htfmr key
        )

        await sub.handle(event)

        exit_settings = _resolved_exit_settings(engine)
        # Stop loss should be the profile's untouched value (30, not
        # the HTFMR-style override).
        assert exit_settings.stop_loss is not None
        assert exit_settings.stop_loss.initial == 30.0
        # No atr_scale override (FVGREV doesn't strip it).
        # fixed_twotp should be the profile's 100/100, not scaled.
        assert exit_settings.take_profit is not None
        ft = exit_settings.take_profit.fixed_twotp
        assert ft is not None
        assert ft.tp1_pts == 100.0
        assert ft.tp2_pts == 100.0
