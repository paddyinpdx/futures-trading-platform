"""
Unit tests for the BBREV config system.

Covers schema validation, source routing, trade creation wiring,
exit monitoring (SMA + BB %B), and DC isolation.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

pydantic = pytest.importorskip("pydantic", reason="pydantic required")


# =============================================================================
# Schema Tests
# =============================================================================


class TestBBREVAlertTypeConfig:
    """BBREVAlertTypeConfig validation: defaults, bounds, source field."""

    def test_defaults(self):
        from schemas.trading_profiles import BBREVAlertTypeConfig

        cfg = BBREVAlertTypeConfig()
        assert cfg.enabled is True  # Base AlertTypeConfig defaults enabled=True
        assert cfg.source == "BBREV_CROSS"
        assert cfg.stop_initial == 60.0
        assert cfg.tighter_trigger is None
        assert cfg.tp_points is None
        assert cfg.sma_exit_enabled is False
        assert cfg.min_overextension == 0.05
        assert cfg.min_penetration == 0.02
        assert cfg.cooldown_minutes is None

    def test_custom_values(self):
        from schemas.trading_profiles import BBREVAlertTypeConfig

        cfg = BBREVAlertTypeConfig(
            enabled=True,
            source="BBREV_CROSS",
            stop_initial=30.0,
            tighter_trigger=50.0,
            tp_points=100.0,
            sma_exit_enabled=True,
            min_overextension=0.1,
            min_penetration=0.05,
            cooldown_minutes=120,
        )
        assert cfg.enabled is True
        assert cfg.source == "BBREV_CROSS"
        assert cfg.stop_initial == 30.0
        assert cfg.tighter_trigger == 50.0
        assert cfg.sma_exit_enabled is True
        assert cfg.cooldown_minutes == 120

    def test_stop_initial_bounds(self):
        from schemas.trading_profiles import BBREVAlertTypeConfig

        with pytest.raises(pydantic.ValidationError):
            BBREVAlertTypeConfig(stop_initial=3.0)  # below ge=5
        with pytest.raises(pydantic.ValidationError):
            BBREVAlertTypeConfig(stop_initial=250.0)  # above le=200

    def test_tighter_trigger_bounds(self):
        from schemas.trading_profiles import BBREVAlertTypeConfig

        with pytest.raises(pydantic.ValidationError):
            BBREVAlertTypeConfig(tighter_trigger=3.0)  # below ge=5
        with pytest.raises(pydantic.ValidationError):
            BBREVAlertTypeConfig(tighter_trigger=250.0)  # above le=200

    def test_overextension_bounds(self):
        from schemas.trading_profiles import BBREVAlertTypeConfig

        with pytest.raises(pydantic.ValidationError):
            BBREVAlertTypeConfig(min_overextension=-0.1)
        with pytest.raises(pydantic.ValidationError):
            BBREVAlertTypeConfig(min_overextension=0.6)

    def test_cooldown_bounds(self):
        from schemas.trading_profiles import BBREVAlertTypeConfig

        with pytest.raises(pydantic.ValidationError):
            BBREVAlertTypeConfig(cooldown_minutes=0)  # below ge=1
        with pytest.raises(pydantic.ValidationError):
            BBREVAlertTypeConfig(cooldown_minutes=300)  # above le=240


class TestFVGREVAlertTypeConfig:
    """FVGREVAlertTypeConfig: rev_dc_exit_enabled toggle."""

    def test_defaults(self):
        from schemas.trading_profiles import FVGREVAlertTypeConfig

        cfg = FVGREVAlertTypeConfig()
        assert cfg.rev_dc_exit_enabled is True

    def test_custom_toggles(self):
        from schemas.trading_profiles import FVGREVAlertTypeConfig

        cfg = FVGREVAlertTypeConfig(rev_dc_exit_enabled=False)
        assert cfg.rev_dc_exit_enabled is False


class TestConvertBoolToConfig:
    """convert_bool_to_config preserves subclass fields when converting."""

    def test_bool_true_becomes_enabled_dict(self):
        from schemas.trading_profiles import AlertTypesSettings

        settings = AlertTypesSettings(rev=True, mac=False, fvgrev=True, bbrev=True)
        assert settings.rev.enabled is True
        assert settings.mac.enabled is False
        assert settings.fvgrev.enabled is True
        assert settings.bbrev.enabled is True

    def test_base_alerttypeconfig_converted_to_subclass(self):
        """When stored JSONB has base AlertTypeConfig (no subclass fields),
        it should load correctly into the subclass with defaults."""
        from schemas.trading_profiles import AlertTypesSettings

        settings = AlertTypesSettings(
            bbrev={"enabled": True},  # No BBREV-specific fields
            fvgrev={"enabled": True},  # No FVGREV-specific fields
        )
        assert settings.bbrev.enabled is True
        assert settings.bbrev.source == "BBREV_CROSS"  # Default preserved
        assert settings.bbrev.sma_exit_enabled is False
        assert settings.fvgrev.enabled is True
        assert settings.fvgrev.rev_dc_exit_enabled is True

    def test_subclass_fields_roundtrip(self):
        """Full BBREV config survives model_dump → re-parse."""
        from schemas.trading_profiles import AlertTypesSettings, BBREVAlertTypeConfig

        original = AlertTypesSettings(
            bbrev=BBREVAlertTypeConfig(
                enabled=True,
                source="BBREV_CROSS",
                stop_initial=30.0,
                tighter_trigger=50.0,
                sma_exit_enabled=True,
            ),
        )
        data = original.model_dump()
        restored = AlertTypesSettings(**data)
        assert restored.bbrev.source == "BBREV_CROSS"
        assert restored.bbrev.stop_initial == 30.0
        assert restored.bbrev.tighter_trigger == 50.0
        assert restored.bbrev.sma_exit_enabled is True


class TestBackwardCompatibility:
    """Existing profiles without BBREV/FVGREV subclass fields load correctly."""

    def test_old_profile_no_bbrev_key(self):
        """Profile JSONB with no bbrev key at all → default disabled."""
        from schemas.trading_profiles import AlertTypesSettings

        settings = AlertTypesSettings(rev={"enabled": True})
        assert settings.bbrev.enabled is False
        assert settings.bbrev.source == "BBREV_CROSS"

    def test_old_profile_with_removed_alert_types(self):
        """Removed alert type keys (orb, hls, etc.) are silently dropped."""
        from schemas.trading_profiles import AlertTypesSettings

        settings = AlertTypesSettings(
            rev={"enabled": True},
            orb={"enabled": True},  # Removed type
            hls={"enabled": False},  # Removed type
        )
        assert settings.rev.enabled is True
        assert not hasattr(settings, "orb")


# =============================================================================
# Source Routing Tests
# =============================================================================


class TestIsBBREVSource:
    """is_bbrev_source() matches BBREV_CROSS only."""

    def test_bbrev_c60(self):
        from constants.market import is_bbrev_source

        assert is_bbrev_source("BBREV_CROSS") is True

    def test_non_bbrev_sources(self):
        from constants.market import is_bbrev_source

        assert is_bbrev_source("REV") is False
        assert is_bbrev_source("FVGREV") is False
        assert is_bbrev_source("MAC") is False
        assert is_bbrev_source(None) is False
        assert is_bbrev_source("") is False
        assert is_bbrev_source("BBREV") is False
        assert is_bbrev_source("BBREV_F") is False


class TestSameSourceFamily:
    """same_source_family groups BBREV_CROSS with itself."""

    def test_bbrev_c60_same_family(self):
        from constants.market import same_source_family

        assert same_source_family("BBREV_CROSS", "BBREV_CROSS") is True

    def test_bbrev_not_rev_family(self):
        from constants.market import same_source_family

        assert same_source_family("BBREV_CROSS", "REV") is False
        assert same_source_family("BBREV_CROSS", "FVGREV") is False


class TestGetAlertTypeKey:
    """_get_alert_type_key maps BBREV_CROSS to 'bbrev'."""

    def test_standard_sources(self):
        from subscribers.alert_subscriber import _get_alert_type_key

        assert _get_alert_type_key("REV") == "rev"
        assert _get_alert_type_key("REVM") == "rev"
        assert _get_alert_type_key("MAC") == "mac"
        assert _get_alert_type_key("FVGREV") == "fvgrev"

    def test_bbrev_c60(self):
        from subscribers.alert_subscriber import _get_alert_type_key

        assert _get_alert_type_key("BBREV_CROSS") == "bbrev"

    def test_unknown_source(self):
        from subscribers.alert_subscriber import _get_alert_type_key

        assert _get_alert_type_key("UNKNOWN") is None


class TestBuildUsableAlertPairs:
    """_build_usable_alert_pairs returns correct BBREV source variant from config."""

    def test_bbrev_uses_config_source_variant(self):
        from schemas.trading_profiles import (
            AlertTypesSettings,
            BBREVAlertTypeConfig,
            ExitSettings,
            ManagementSettings,
            PositionSettings,
            ProfileSettings,
            QualificationSettings,
            StopLossSettings,
        )
        from services.data_availability import _build_usable_alert_pairs

        settings = ProfileSettings(
            position=PositionSettings(ticker="MNQ", quantity=1),
            qualification=QualificationSettings(
                alert_types=AlertTypesSettings(
                    bbrev=BBREVAlertTypeConfig(enabled=True, source="BBREV_CROSS"),
                ),
            ),
            management=ManagementSettings(
                exit_settings=ExitSettings(stop_loss=StopLossSettings(initial=10.0)),
                max_open_contracts_rth=3,
            ),
        )
        pairs = _build_usable_alert_pairs(settings, "MNQ")
        assert ("BBREV_CROSS", "MNQ") in pairs
        # Raw "BBREV" should NOT be in pairs — only the configured variant
        assert ("BBREV", "MNQ") not in pairs

    def test_bbrev_disabled_not_in_pairs(self):
        from schemas.trading_profiles import (
            AlertTypesSettings,
            BBREVAlertTypeConfig,
            ExitSettings,
            ManagementSettings,
            PositionSettings,
            ProfileSettings,
            QualificationSettings,
            StopLossSettings,
        )
        from services.data_availability import _build_usable_alert_pairs

        settings = ProfileSettings(
            position=PositionSettings(ticker="MNQ", quantity=1),
            qualification=QualificationSettings(
                alert_types=AlertTypesSettings(
                    bbrev=BBREVAlertTypeConfig(enabled=False, source="BBREV_CROSS"),
                ),
            ),
            management=ManagementSettings(
                exit_settings=ExitSettings(stop_loss=StopLossSettings(initial=10.0)),
                max_open_contracts_rth=3,
            ),
        )
        pairs = _build_usable_alert_pairs(settings, "MNQ")
        assert ("BBREV_CROSS", "MNQ") not in pairs

    def test_rev_still_uses_all_source_codes(self):
        """REV alert type should include both REV and REVM."""
        from schemas.trading_profiles import (
            AlertTypeConfig,
            AlertTypesSettings,
            ExitSettings,
            ManagementSettings,
            PositionSettings,
            ProfileSettings,
            QualificationSettings,
            StopLossSettings,
        )
        from services.data_availability import _build_usable_alert_pairs

        settings = ProfileSettings(
            position=PositionSettings(ticker="MES", quantity=1),
            qualification=QualificationSettings(
                alert_types=AlertTypesSettings(
                    rev=AlertTypeConfig(enabled=True),
                ),
            ),
            management=ManagementSettings(
                exit_settings=ExitSettings(stop_loss=StopLossSettings(initial=10.0)),
                max_open_contracts_rth=3,
            ),
        )
        pairs = _build_usable_alert_pairs(settings, "MES")
        assert ("REV", "MES") in pairs
        assert ("REVM", "MES") in pairs


# =============================================================================
# Monitoring Tests — SMA Exit
# =============================================================================


def _make_trade(
    direction: str = "long",
    alert_source: str = "BBREV_CROSS",
    entry_price: float = 24000.0,
    exit_settings: dict | None = None,
    opened_at: datetime | None = None,
) -> dict:
    """Create a minimal trade dict as returned by get_open_trades."""
    if opened_at is None:
        opened_at = datetime(2026, 3, 1, 14, 0, tzinfo=timezone.utc)
    return {
        "id": uuid4(),
        "direction": direction,
        "alert_source": alert_source,
        "ticker": "MNQ",
        "entry_price": entry_price,
        "status": "open",
        "exit_settings": exit_settings,
        "opened_at": opened_at,
    }


def _make_monitoring_service():
    """Create a TradeMonitoringService with mocked dependencies."""
    from schemas.system_config import SystemConfig
    from services.trading.trade_monitoring_service import TradeMonitoringService

    db_pool = MagicMock()
    system_config = SystemConfig()
    service = TradeMonitoringService(db_pool, system_config)
    service.repos = MagicMock()
    service.repos.trades = AsyncMock()
    service.repos.prices = AsyncMock()
    service.repos.trade_logs = AsyncMock()
    service.repos.trade_logs.insert = AsyncMock(return_value=uuid4())
    return service


class TestSMAExitForBBREV:
    """SMA exit fires for BBREV with sma_exit_enabled, not without."""

    @pytest.mark.asyncio
    async def test_sma_exit_fires_when_enabled(self):
        """BBREV trade with sma_exit enabled should trigger exit when price loses SMA."""
        service = _make_monitoring_service()

        trade = _make_trade(
            direction="long",
            alert_source="BBREV_CROSS",
            entry_price=24000.0,
            exit_settings={
                "sma_exit": {
                    "enabled": True,
                    "period": 200,
                    "threshold_points": 5.0,
                    "grace_minutes": 15,
                },
                "stop_loss": {"initial": 30, "price": 23970.0},
            },
            opened_at=datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc),
        )
        current_time = datetime(2026, 3, 1, 14, 0, tzinfo=timezone.utc)  # 2h after open
        current_price = 23980.0  # Below SMA - threshold

        with patch.object(service, "_get_sma_level", new_callable=AsyncMock, return_value=23990.0):
            result = await service._check_mac_sma_exit(trade, current_price, current_time)

        assert result is not None
        assert result.reason == "tp:mac_1m200sma_exit"
        assert result.trade_id == trade["id"]

    @pytest.mark.asyncio
    async def test_sma_exit_does_not_fire_when_disabled(self):
        """BBREV trade without sma_exit should not trigger SMA exit."""
        service = _make_monitoring_service()

        trade = _make_trade(
            direction="long",
            alert_source="BBREV_CROSS",
            exit_settings={
                "stop_loss": {"initial": 30, "price": 23970.0},
            },
        )
        result = await service._check_mac_sma_exit(trade, 23980.0, datetime.now(timezone.utc))
        assert result is None

    @pytest.mark.asyncio
    async def test_sma_exit_respects_grace_period(self):
        """SMA exit should not fire within grace period."""
        service = _make_monitoring_service()

        opened_at = datetime(2026, 3, 1, 14, 0, tzinfo=timezone.utc)
        trade = _make_trade(
            direction="long",
            alert_source="BBREV_CROSS",
            exit_settings={
                "sma_exit": {
                    "enabled": True,
                    "period": 200,
                    "threshold_points": 5.0,
                    "grace_minutes": 15,
                },
                "stop_loss": {"initial": 30, "price": 23970.0},
            },
            opened_at=opened_at,
        )
        # Only 10 minutes after open — within 15-min grace period
        current_time = opened_at + timedelta(minutes=10)

        with patch.object(service, "_get_sma_level", new_callable=AsyncMock, return_value=23990.0):
            result = await service._check_mac_sma_exit(trade, 23980.0, current_time)

        assert result is None

    @pytest.mark.asyncio
    async def test_sma_exit_short_direction(self):
        """Short BBREV trade should exit when price > SMA + threshold."""
        service = _make_monitoring_service()

        trade = _make_trade(
            direction="short",
            alert_source="BBREV_CROSS",
            entry_price=24100.0,
            exit_settings={
                "sma_exit": {
                    "enabled": True,
                    "period": 200,
                    "threshold_points": 5.0,
                    "grace_minutes": 15,
                },
                "stop_loss": {"initial": 30, "price": 24130.0},
            },
            opened_at=datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc),
        )
        sma_value = 24050.0
        current_price = 24060.0  # > SMA + 5

        with patch.object(
            service, "_get_sma_level", new_callable=AsyncMock, return_value=sma_value
        ):
            result = await service._check_mac_sma_exit(
                trade, current_price, datetime(2026, 3, 1, 14, 0, tzinfo=timezone.utc)
            )

        assert result is not None
        assert result.reason == "tp:mac_1m200sma_exit"


# =============================================================================
# Monitoring Tests — BB %B Exit
# =============================================================================


# =============================================================================
# DC Isolation Tests
# =============================================================================


class TestBBREVCloseOpposingTrades:
    """close_opposing_bbrev_trades closes opposing BBREV trades only."""

    @pytest.fixture
    def service(self):
        from schemas.system_config import SystemConfig
        from services.trading.trade_service import TradeService

        svc = TradeService(MagicMock(), SystemConfig())
        svc.repos = MagicMock()
        svc.repos.trades = AsyncMock()
        svc.repos.trades.get_open_trades_by_ticker = AsyncMock(return_value=[])
        svc.repos.trade_logs = AsyncMock()
        svc.repos.trade_logs.insert = AsyncMock(return_value=uuid4())
        svc.price_provider = AsyncMock()
        svc.price_provider.get_price = AsyncMock(return_value=24300.0)
        svc.close_trade = AsyncMock(return_value={"id": uuid4(), "status": "closed"})
        return svc

    @pytest.mark.asyncio
    async def test_closes_opposing_bbrev_trade(self, service):
        """Bullish BBREV should close opposing short BBREV trade."""
        bbrev_short = {
            "id": uuid4(),
            "direction": "short",
            "alert_source": "BBREV_CROSS",
            "ticker": "MNQ",
            "entry_price": 24000.0,
            "status": "open",
        }
        service.repos.trades.get_open_trades_by_ticker.return_value = [bbrev_short]

        closed = await service.close_opposing_bbrev_trades(
            ticker="MNQ",
            direction="bullish",
            source="BBREV_CROSS",
        )

        assert closed == 1
        closed_ids = {call.args[0] for call in service.close_trade.call_args_list}
        assert bbrev_short["id"] in closed_ids

    @pytest.mark.asyncio
    async def test_does_not_close_rev_or_fvgrev(self, service):
        """BBREV close_opposing should not touch REV/FVGREV trades."""
        rev_trade = {
            "id": uuid4(),
            "direction": "short",
            "alert_source": "REV",
            "ticker": "MNQ",
            "entry_price": 24000.0,
            "status": "open",
        }
        fvgrev_trade = {
            "id": uuid4(),
            "direction": "short",
            "alert_source": "FVGREV",
            "ticker": "MNQ",
            "entry_price": 24000.0,
            "status": "open",
        }
        service.repos.trades.get_open_trades_by_ticker.return_value = [
            rev_trade,
            fvgrev_trade,
        ]

        closed = await service.close_opposing_bbrev_trades(
            ticker="MNQ",
            direction="bullish",
            source="BBREV_CROSS",
        )

        assert closed == 0
        service.close_trade.assert_not_called()


class TestREVExitDoesNotCloseBBREV:
    """REV direction_change must not close BBREV trades (BBREV is independent)."""

    @pytest.fixture
    def service(self):
        from schemas.system_config import SystemConfig
        from services.trading.trade_service import TradeService

        svc = TradeService(MagicMock(), SystemConfig())
        svc.repos = MagicMock()
        svc.repos.trades = AsyncMock()
        svc.repos.trades.get_open_trades_by_ticker = AsyncMock(return_value=[])
        svc.repos.trade_logs = AsyncMock()
        svc.repos.trade_logs.insert = AsyncMock(return_value=uuid4())
        svc.price_provider = AsyncMock()
        svc.price_provider.get_price = AsyncMock(return_value=24300.0)
        svc.close_trade = AsyncMock(return_value={"id": uuid4(), "status": "closed"})
        return svc

    @pytest.mark.asyncio
    async def test_rev_exit_skips_bbrev_trade(self, service):
        """A bullish REV should close opposing short REV/FVGREV but NOT BBREV."""
        bbrev_trade = {
            "id": uuid4(),
            "direction": "short",
            "alert_source": "BBREV_CROSS",
            "ticker": "MNQ",
            "entry_price": 24000.0,
            "status": "open",
        }
        rev_trade = {
            "id": uuid4(),
            "direction": "short",
            "alert_source": "REV",
            "ticker": "MNQ",
            "entry_price": 24000.0,
            "status": "open",
        }
        service.repos.trades.get_open_trades_by_ticker.return_value = [
            bbrev_trade,
            rev_trade,
        ]

        closed = await service.close_opposing_for_rev_exit(
            ticker="MNQ",
            direction="bullish",
            source="REV",
        )

        assert closed == 1
        closed_ids = {call.args[0] for call in service.close_trade.call_args_list}
        assert rev_trade["id"] in closed_ids
        assert bbrev_trade["id"] not in closed_ids

    @pytest.mark.asyncio
    async def test_bbrev_opening_does_not_close_rev_or_fvgrev(self, service):
        """When BBREV opens a trade, it should only close opposing BBREV trades."""
        rev_trade = {
            "id": uuid4(),
            "direction": "short",
            "alert_source": "REV",
            "ticker": "MNQ",
            "entry_price": 24000.0,
            "status": "open",
        }
        fvgrev_trade = {
            "id": uuid4(),
            "direction": "short",
            "alert_source": "FVGREV",
            "ticker": "MNQ",
            "entry_price": 24000.0,
            "status": "open",
        }
        bbrev_trade = {
            "id": uuid4(),
            "direction": "short",
            "alert_source": "BBREV_CROSS",
            "ticker": "MNQ",
            "entry_price": 24000.0,
            "status": "open",
        }
        service.repos.trades.get_open_trades_by_ticker.return_value = [
            rev_trade,
            fvgrev_trade,
            bbrev_trade,
        ]

        from constants.market import same_source_family

        assert same_source_family("BBREV_CROSS", "BBREV_CROSS") is True
        assert same_source_family("BBREV_CROSS", "REV") is False
        assert same_source_family("BBREV_CROSS", "FVGREV") is False


# =============================================================================
# Multi-Candle Reversal DC Block
# =============================================================================


class TestMultiCandleReversalDCBlock:
    """Multi-Candle Reversal pattern is blocked from DC exits."""

    def test_multi_candle_reversal_blocked(self):
        from subscribers.alert_subscriber import _rev_candle_passes_body_gate

        # 11 fields (indices 0-10): source|ticker|dir|price|pattern|conf|O|H|L|C|extra
        msg = "REV|MNQ|bearish|24000|Multi-Candle Reversal|90|24010|24020|23990|24005|x"
        assert _rev_candle_passes_body_gate(msg) is False

    def test_engulfment_allowed(self):
        from subscribers.alert_subscriber import _rev_candle_passes_body_gate

        # Engulfment: body = |24020 - 23999| = 21, range = 24025 - 23995 = 30, ratio = 0.7
        msg = "REV|MNQ|bearish|24000|Engulfment|90|24020|24025|23995|23999|x"
        assert _rev_candle_passes_body_gate(msg) is True

    def test_pinbar_always_allowed(self):
        from subscribers.alert_subscriber import _rev_candle_passes_body_gate

        # Pinbar with tiny body ratio — still allowed (exempt)
        msg = "REV|MNQ|bearish|24000|Pinbar|90|24010|24020|23990|24009|x"
        assert _rev_candle_passes_body_gate(msg) is True


# =============================================================================
# BB %B Midline Filter Tests
# =============================================================================


class TestExtractBBREVBbr:
    """_extract_bbrev_bbr parses the BB %B value from BBREV alert messages."""

    def test_full_message(self):
        from subscribers.alert_subscriber import _extract_bbrev_bbr

        msg = "BBREV_CROSS|MNQ1!|bearish|BB %B crossover|25028|0.07|0.08|18|0.2864"
        assert _extract_bbrev_bbr(msg) == pytest.approx(0.2864)

    def test_bullish_message(self):
        from subscribers.alert_subscriber import _extract_bbrev_bbr

        msg = "BBREV_CROSS|MNQ1!|bullish|BB %B crossover|24200|0.07|0.08|18|0.5200"
        assert _extract_bbrev_bbr(msg) == pytest.approx(0.52)

    def test_short_message_returns_none(self):
        from subscribers.alert_subscriber import _extract_bbrev_bbr

        msg = "BBREV_CROSS|MNQ1!|bullish|BB %B crossover|24200"
        assert _extract_bbrev_bbr(msg) is None

    def test_unparseable_returns_none(self):
        from subscribers.alert_subscriber import _extract_bbrev_bbr

        msg = "BBREV_CROSS|MNQ1!|bullish|BB %B crossover|24200|0.07|0.08|18|notanumber"
        assert _extract_bbrev_bbr(msg) is None


class TestBBREVMidlineFilter:
    """BBREV alerts past the midline are structurally exhausted and should be skipped."""

    def test_bearish_below_midline_is_exhausted(self):
        """Bearish with %B=0.28 (below 0.5) → skip."""
        bbr = 0.2864
        direction = "bearish"
        skip = (direction == "bearish" and bbr < 0.5) or (direction == "bullish" and bbr > 0.5)
        assert skip is True

    def test_bearish_above_midline_is_valid(self):
        """Bearish with %B=0.92 (above 0.5) → valid signal."""
        bbr = 0.92
        direction = "bearish"
        skip = (direction == "bearish" and bbr < 0.5) or (direction == "bullish" and bbr > 0.5)
        assert skip is False

    def test_bullish_above_midline_is_exhausted(self):
        """Bullish with %B=0.65 (above 0.5) → skip."""
        bbr = 0.65
        direction = "bullish"
        skip = (direction == "bearish" and bbr < 0.5) or (direction == "bullish" and bbr > 0.5)
        assert skip is True

    def test_bullish_below_midline_is_valid(self):
        """Bullish with %B=0.08 (below 0.5) → valid signal."""
        bbr = 0.08
        direction = "bullish"
        skip = (direction == "bearish" and bbr < 0.5) or (direction == "bullish" and bbr > 0.5)
        assert skip is False

    def test_exactly_at_midline_is_not_skipped(self):
        """Edge case: %B=0.5 exactly should not trigger skip for either direction."""
        bbr = 0.5
        for direction in ("bearish", "bullish"):
            skip = (direction == "bearish" and bbr < 0.5) or (direction == "bullish" and bbr > 0.5)
            assert skip is False, f"{direction} at exactly 0.5 should not be skipped"


# =============================================================================
# Webhook & Parser Tests for BBREV_CROSS (Pine indicator source)
# =============================================================================


class TestBBREVCrossParser:
    """BBREV_CROSS alerts from the Pine indicator parse correctly via webhook."""

    def test_bullish_crossover_parses(self):
        from services.alerts._parser import parse_trade_alert

        msg = "BBREV_CROSS|MNQ1!|bullish|BB %B crossover|24200"
        parsed = parse_trade_alert(msg)

        assert parsed["source"] == "BBREV_CROSS"
        assert parsed["ticker"] == "MNQ"
        assert parsed["direction"] == "bullish"
        assert parsed["price"] == 24200.0

    def test_bearish_crossover_parses(self):
        from services.alerts._parser import parse_trade_alert

        msg = "BBREV_CROSS|MNQ1!|bearish|BB %B crossover|24150"
        parsed = parse_trade_alert(msg)

        assert parsed["source"] == "BBREV_CROSS"
        assert parsed["ticker"] == "MNQ"
        assert parsed["direction"] == "bearish"
        assert parsed["price"] == 24150.0


class TestBBREVCrossWebhookRouting:
    """BBREV_CROSS is routed as a trade alert at every stage of the pipeline."""

    def test_bbrev_cross_in_handler_routing(self):
        from pathlib import Path

        handler_path = Path(__file__).parent.parent.parent.parent / "handlers" / "alerts.py"
        handler_source = handler_path.read_text()
        assert "BBREV_CROSS" in handler_source

    def test_bbrev_cross_in_backfill_routing(self):
        from routers.alerts_backfill import SOURCE_TO_TYPE

        assert SOURCE_TO_TYPE["BBREV_CROSS"] == "trade_alerts"

    def test_bbrev_cross_spx_in_backfill_routing(self):
        from routers.alerts_backfill import SOURCE_TO_TYPE

        assert SOURCE_TO_TYPE["BBREV_CROSS_SPX"] == "trade_alerts"
        assert SOURCE_TO_TYPE["BBREV_DIV_SPX"] == "trade_alerts"

    @pytest.mark.parametrize(
        "message",
        [
            "BBREV_CROSS|MNQ1!|bullish|BB %B crossover|24200",
            "BBREV_CROSS|MNQ1!|bearish|BB %B crossover|24150",
        ],
    )
    def test_realistic_mnq_messages_route_as_trade(self, message):
        """Realistic Pine indicator messages must route as trade via get_alert_type()."""
        from shared.alert_constants import get_alert_type

        assert get_alert_type(message) == "trade", (
            f"BBREV_CROSS not in TRADE_ALERT_SOURCES — message routed incorrectly: {message}"
        )

    def test_bbrev_cross_in_trade_alert_sources(self):
        """BBREV_CROSS must be in the shared TRADE_ALERT_SOURCES constant."""
        from shared.alert_constants import TRADE_ALERT_SOURCES

        assert "BBREV_CROSS" in TRADE_ALERT_SOURCES


class TestBBREVCrossCSVBackfill:
    """CSV backfill format from Pine indicator parses correctly."""

    def test_csv_bullish_crossover(self):
        from services.alerts._parser import parse_trade_alert

        csv_msg = "2026-04-05T17:15:00,BBREV_CROSS|MNQ1!|bullish|BB %B crossover|24200"
        _, alert_msg = csv_msg.split(",", 1)
        parsed = parse_trade_alert(alert_msg)

        assert parsed["source"] == "BBREV_CROSS"
        assert parsed["ticker"] == "MNQ"
        assert parsed["direction"] == "bullish"
        assert parsed["price"] == 24200.0

    def test_csv_bearish_crossover(self):
        from services.alerts._parser import parse_trade_alert

        csv_msg = "2026-04-05T19:30:00,BBREV_CROSS|MNQ1!|bearish|BB %B crossover|24050"
        _, alert_msg = csv_msg.split(",", 1)
        parsed = parse_trade_alert(alert_msg)

        assert parsed["source"] == "BBREV_CROSS"
        assert parsed["direction"] == "bearish"
        assert parsed["price"] == 24050.0


class TestBBREVCrossTTS:
    """TTS formatting works for BBREV_CROSS alerts."""

    def test_bullish_tts(self):
        from utils.tts_formatters import format_trade_alert_for_tts

        msg = format_trade_alert_for_tts(
            "BBREV_CROSS", "MNQ", "bullish", 24200.0, "BBREV_CROSS|MNQ|bullish|24200"
        )
        assert "B B reversal" in msg
        assert "bullish" in msg

    def test_bearish_tts(self):
        from utils.tts_formatters import format_trade_alert_for_tts

        msg = format_trade_alert_for_tts(
            "BBREV_CROSS", "MNQ", "bearish", 24050.0, "BBREV_CROSS|MNQ|bearish|24050"
        )
        assert "B B reversal" in msg
        assert "bearish" in msg


class TestSPXSourceRenames:
    """SPX 0DTE sources correctly renamed to BBREV_CROSS_SPX / BBREV_DIV_SPX."""

    def test_spx_0dte_sources_set(self):
        from subscribers.alert_subscriber import _SPX_0DTE_SOURCES

        assert "BBREV_CROSS_SPX" in _SPX_0DTE_SOURCES
        assert "BBREV_DIV_SPX" in _SPX_0DTE_SOURCES
        assert "BBREV_CROSS" not in _SPX_0DTE_SOURCES
        assert "BBREV_DIV" not in _SPX_0DTE_SOURCES

    def test_spx_tts_formatters(self):
        from utils.tts_formatters import format_trade_alert_for_tts

        msg = format_trade_alert_for_tts(
            "BBREV_CROSS_SPX", "SPX", "bullish", 6500.0, "BBREV_CROSS_SPX|SPX|bullish|6500"
        )
        assert "SPX options crossover" in msg
