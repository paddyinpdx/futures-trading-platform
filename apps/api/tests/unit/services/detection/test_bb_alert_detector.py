"""Unit tests for the live BBREV alert detector."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services.detection.bb_alert_detector import BBAlertDetector, _MAX_1M_CANDLES, _MAX_5M_CANDLES


def _make_detector(
    profile_settings=None,
) -> tuple[BBAlertDetector, MagicMock, MagicMock]:
    """Create a BBAlertDetector with mocked dependencies."""
    db_pool = AsyncMock()
    get_db_pool = MagicMock(return_value=db_pool)

    pcs = MagicMock()
    if profile_settings is not None:
        pcs.get_profile_settings = AsyncMock(return_value=profile_settings)
    else:
        pcs.get_profile_settings = AsyncMock(return_value=None)
    get_pcs = MagicMock(return_value=pcs)

    detector = BBAlertDetector(
        get_db_pool=get_db_pool,
        get_profile_config_service=get_pcs,
    )
    return detector, db_pool, pcs


def _make_event(
    ticker: str = "MNQ",
    price: float = 25000.0,
    ts: datetime | None = None,
) -> MagicMock:
    """Create a mock PriceUpdatedEvent."""
    if ts is None:
        ts = datetime(2026, 3, 15, 15, 0, 0, tzinfo=timezone.utc)
    event = MagicMock()
    event.ticker = ticker
    event.price = price
    event.timestamp = ts
    return event


def _make_bbrev_settings():
    """Create ProfileSettings with BBREV enabled."""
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

    return ProfileSettings(
        position=PositionSettings(ticker="MNQ", quantity=1),
        qualification=QualificationSettings(
            alert_types=AlertTypesSettings(
                bbrev=BBREVAlertTypeConfig(
                    enabled=True,
                    source="BBREV_C60",
                    min_overextension=0.0,
                    min_penetration=0.0,
                    cooldown_minutes=None,
                ),
            ),
        ),
        management=ManagementSettings(
            exit_settings=ExitSettings(stop_loss=StopLossSettings(initial=30.0)),
            max_open_contracts_rth=3,
        ),
    )


class TestComputePctB:
    """Test the internal BB %B computation (delegates to utils/indicators)."""

    def test_pctb_at_middle_band(self):
        """Price at SMA should give %B near 0.5."""
        detector, _, _ = _make_detector()
        closes = [100.0] * 20
        pctb = detector._compute_pctb(closes)
        assert pctb == 0.5

    def test_pctb_at_upper_band(self):
        """Price well above SMA should give %B > 1.0."""
        detector, _, _ = _make_detector()
        closes = [100.0] * 19 + [110.0]
        pctb = detector._compute_pctb(closes)
        assert pctb is not None
        assert pctb > 1.0

    def test_pctb_at_lower_band(self):
        """Price well below SMA should give %B < 0.0."""
        detector, _, _ = _make_detector()
        closes = [100.0] * 19 + [90.0]
        pctb = detector._compute_pctb(closes)
        assert pctb is not None
        assert pctb < 0.0

    def test_insufficient_data(self):
        """Less than BB_PERIOD candles returns None."""
        detector, _, _ = _make_detector()
        pctb = detector._compute_pctb([100.0] * 10)
        assert pctb is None


class TestCandleBoundary:
    def test_floor_to_5m(self):
        ts = datetime(2026, 3, 15, 14, 37, 22, tzinfo=timezone.utc)
        floored = BBAlertDetector._floor_to_interval(ts, 5)
        assert floored.minute == 35
        assert floored.second == 0

    def test_floor_to_1m(self):
        ts = datetime(2026, 3, 15, 14, 37, 22, tzinfo=timezone.utc)
        floored = BBAlertDetector._floor_to_interval(ts, 1)
        assert floored.minute == 37
        assert floored.second == 0


class TestDayReset:
    @pytest.mark.asyncio
    async def test_new_day_resets_state(self):
        """State should be cleared on a new trading day."""
        detector, _, _ = _make_detector()

        event1 = _make_event(ts=datetime(2026, 3, 15, 15, 0, 0, tzinfo=timezone.utc))
        await detector.handle(event1)
        assert detector._current_date is not None

        detector._candle_5m_closes["MNQ"] = deque([100.0] * 5, maxlen=_MAX_5M_CANDLES)
        detector._last_alert_ts["MNQ"] = {"bullish": datetime.now(timezone.utc)}

        event2 = _make_event(ts=datetime(2026, 3, 16, 15, 0, 0, tzinfo=timezone.utc))
        await detector.handle(event2)

        assert detector._candle_5m_closes.get("MNQ") is None
        assert detector._last_alert_ts.get("MNQ") is None


class TestCrossoverDetection:
    @pytest.mark.asyncio
    async def test_bearish_crossover_generates_alert(self):
        """When prev %B > 1.0 and curr %B < 1.0, a bearish alert fires."""
        settings = _make_bbrev_settings()
        detector, db_pool, pcs = _make_detector(profile_settings=settings)

        detector._candle_5m_closes["MNQ"] = deque([25000.0] * 20, maxlen=_MAX_5M_CANDLES)
        # Seed prev %B from a prior candle
        detector._prev_pctb["MNQ"] = 1.2

        with patch.object(detector, "_compute_pctb", return_value=0.8):
            with patch.object(detector, "_store_indicator", new_callable=AsyncMock):
                with patch.object(
                    detector, "_store_and_publish_alert", new_callable=AsyncMock
                ) as mock_alert:
                    await detector._on_5m_close(
                        "MNQ", 24950.0, datetime(2026, 3, 15, 15, 5, 0, tzinfo=timezone.utc)
                    )

                    mock_alert.assert_called_once()
                    call_kwargs = mock_alert.call_args[1]
                    assert call_kwargs["direction"] == "bearish"
                    assert call_kwargs["source"] == "BBREV_C60"
                    assert call_kwargs["ticker"] == "MNQ"

    @pytest.mark.asyncio
    async def test_bullish_crossover_generates_alert(self):
        """When prev %B < 0.0 and curr %B > 0.0, a bullish alert fires."""
        settings = _make_bbrev_settings()
        detector, db_pool, pcs = _make_detector(profile_settings=settings)

        detector._candle_5m_closes["MNQ"] = deque([25000.0] * 20, maxlen=_MAX_5M_CANDLES)
        detector._prev_pctb["MNQ"] = -0.2

        with patch.object(detector, "_compute_pctb", return_value=0.1):
            with patch.object(detector, "_store_indicator", new_callable=AsyncMock):
                with patch.object(
                    detector, "_store_and_publish_alert", new_callable=AsyncMock
                ) as mock_alert:
                    await detector._on_5m_close(
                        "MNQ", 24950.0, datetime(2026, 3, 15, 15, 5, 0, tzinfo=timezone.utc)
                    )

                    mock_alert.assert_called_once()
                    call_kwargs = mock_alert.call_args[1]
                    assert call_kwargs["direction"] == "bullish"

    @pytest.mark.asyncio
    async def test_no_crossover_no_alert(self):
        """When %B stays in mid-range, no alert fires."""
        settings = _make_bbrev_settings()
        detector, _, _ = _make_detector(profile_settings=settings)

        detector._candle_5m_closes["MNQ"] = deque([25000.0] * 20, maxlen=_MAX_5M_CANDLES)
        detector._prev_pctb["MNQ"] = 0.6

        with patch.object(detector, "_compute_pctb", return_value=0.5):
            with patch.object(detector, "_store_indicator", new_callable=AsyncMock):
                with patch.object(
                    detector, "_store_and_publish_alert", new_callable=AsyncMock
                ) as mock_alert:
                    await detector._on_5m_close(
                        "MNQ", 25000.0, datetime(2026, 3, 15, 15, 5, 0, tzinfo=timezone.utc)
                    )

                    mock_alert.assert_not_called()

    @pytest.mark.asyncio
    async def test_first_candle_no_crossover(self):
        """First 5m candle has no prev %B cached, so no crossover check."""
        settings = _make_bbrev_settings()
        detector, _, _ = _make_detector(profile_settings=settings)

        detector._candle_5m_closes["MNQ"] = deque([25000.0] * 20, maxlen=_MAX_5M_CANDLES)
        # No prev_pctb seeded — simulates first candle after warmup

        with patch.object(detector, "_compute_pctb", return_value=1.2):
            with patch.object(detector, "_store_indicator", new_callable=AsyncMock):
                with patch.object(
                    detector, "_store_and_publish_alert", new_callable=AsyncMock
                ) as mock_alert:
                    await detector._on_5m_close(
                        "MNQ", 25100.0, datetime(2026, 3, 15, 15, 5, 0, tzinfo=timezone.utc)
                    )

                    mock_alert.assert_not_called()
        # But prev_pctb should now be cached for next candle
        assert detector._prev_pctb["MNQ"] == 1.2

    @pytest.mark.asyncio
    async def test_bbrev_disabled_no_alert(self):
        """When BBREV is disabled in profile, no alerts generated."""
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

        settings = ProfileSettings(
            position=PositionSettings(ticker="MNQ", quantity=1),
            qualification=QualificationSettings(
                alert_types=AlertTypesSettings(
                    bbrev=BBREVAlertTypeConfig(enabled=False),
                ),
            ),
            management=ManagementSettings(
                exit_settings=ExitSettings(stop_loss=StopLossSettings(initial=30.0)),
                max_open_contracts_rth=3,
            ),
        )
        detector, _, _ = _make_detector(profile_settings=settings)
        detector._candle_5m_closes["MNQ"] = deque([25000.0] * 20, maxlen=_MAX_5M_CANDLES)
        detector._prev_pctb["MNQ"] = 1.2

        with patch.object(detector, "_compute_pctb", return_value=0.8):
            with patch.object(detector, "_store_indicator", new_callable=AsyncMock):
                with patch.object(
                    detector, "_store_and_publish_alert", new_callable=AsyncMock
                ) as mock_alert:
                    await detector._on_5m_close(
                        "MNQ", 24950.0, datetime(2026, 3, 15, 15, 5, 0, tzinfo=timezone.utc)
                    )

                    mock_alert.assert_not_called()


class TestCooldown:
    @pytest.mark.asyncio
    async def test_cooldown_suppresses_duplicate(self):
        """Same-direction alert within cooldown window should be suppressed."""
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

        settings = ProfileSettings(
            position=PositionSettings(ticker="MNQ", quantity=1),
            qualification=QualificationSettings(
                alert_types=AlertTypesSettings(
                    bbrev=BBREVAlertTypeConfig(
                        enabled=True,
                        source="BBREV_C60",
                        min_overextension=0.0,
                        min_penetration=0.0,
                        cooldown_minutes=60,
                    ),
                ),
            ),
            management=ManagementSettings(
                exit_settings=ExitSettings(stop_loss=StopLossSettings(initial=30.0)),
                max_open_contracts_rth=3,
            ),
        )
        detector, _, _ = _make_detector(profile_settings=settings)
        detector._candle_5m_closes["MNQ"] = deque([25000.0] * 20, maxlen=_MAX_5M_CANDLES)
        detector._prev_pctb["MNQ"] = 1.2

        detector._last_alert_ts["MNQ"] = {
            "bearish": datetime(2026, 3, 15, 14, 35, 0, tzinfo=timezone.utc)
        }

        with patch.object(detector, "_compute_pctb", return_value=0.8):
            with patch.object(detector, "_store_indicator", new_callable=AsyncMock):
                with patch.object(
                    detector, "_store_and_publish_alert", new_callable=AsyncMock
                ) as mock_alert:
                    await detector._on_5m_close(
                        "MNQ",
                        24950.0,
                        datetime(2026, 3, 15, 15, 5, 0, tzinfo=timezone.utc),
                    )

                    mock_alert.assert_not_called()


class TestTickerFiltering:
    @pytest.mark.asyncio
    async def test_wrong_ticker_no_alert(self):
        """Alerts only fire for the profile's position ticker."""
        settings = _make_bbrev_settings()
        detector, _, _ = _make_detector(profile_settings=settings)
        detector._candle_5m_closes["MES"] = deque([6000.0] * 20, maxlen=_MAX_5M_CANDLES)
        detector._prev_pctb["MES"] = 1.2

        with patch.object(detector, "_compute_pctb", return_value=0.8):
            with patch.object(detector, "_store_indicator", new_callable=AsyncMock):
                with patch.object(
                    detector, "_store_and_publish_alert", new_callable=AsyncMock
                ) as mock_alert:
                    await detector._on_5m_close(
                        "MES", 5950.0, datetime(2026, 3, 15, 15, 5, 0, tzinfo=timezone.utc)
                    )

                    mock_alert.assert_not_called()


class TestSMAComputation:
    @pytest.mark.asyncio
    async def test_1m_sma_stored_when_enough_data(self):
        """200 SMA should be computed and stored after 200+ 1m candles."""
        detector, db_pool, _ = _make_detector()
        detector._candle_1m_closes["MNQ"] = deque(
            [25000.0 + i for i in range(200)], maxlen=_MAX_1M_CANDLES
        )

        with patch.object(detector, "_store_indicator", new_callable=AsyncMock) as mock_store:
            await detector._on_1m_close(
                "MNQ", 25200.0, datetime(2026, 3, 15, 15, 5, 0, tzinfo=timezone.utc)
            )

            mock_store.assert_called_once()
            args = mock_store.call_args
            assert args[0][1] == "sma_1m_200"
            assert isinstance(args[0][3], float)

    @pytest.mark.asyncio
    async def test_1m_sma_not_stored_insufficient_data(self):
        """SMA should not be stored with fewer than 200 candles."""
        detector, _, _ = _make_detector()
        detector._candle_1m_closes["MNQ"] = deque([25000.0] * 100, maxlen=_MAX_1M_CANDLES)

        with patch.object(detector, "_store_indicator", new_callable=AsyncMock) as mock_store:
            await detector._on_1m_close(
                "MNQ", 25000.0, datetime(2026, 3, 15, 15, 5, 0, tzinfo=timezone.utc)
            )

            mock_store.assert_not_called()
