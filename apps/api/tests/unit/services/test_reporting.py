"""
Unit tests for ReportingService.

Tests use a real PostgreSQL database via testcontainers,
with each test isolated via transaction rollback.
"""

import pytest
from datetime import date
from decimal import Decimal
from uuid import uuid4


from services.reporting import ReportingService


@pytest.fixture
async def db_with_closed_trades(db):
    """Database connection with sample closed trades."""
    date.today()

    # Insert winning trade
    await db.execute(
        """
        INSERT INTO trades (
            id, ticker, schwab_account, direction, option_type, strike,
            entry_price, entry_option_price, exit_price, exit_option_price,
            status, opened_at, closed_at, option_pnl_pct, option_pnl_dollars, exit_reason
        )
        VALUES ($1, 'SPX', 'Demo', 'bullish', 'call', 6000.00,
                5995.00, 3.00, 6010.00, 4.50,
                'closed', NOW(), NOW(), 50.0, 150.0, 'target')
    """,
        uuid4(),
    )

    # Insert losing trade
    await db.execute(
        """
        INSERT INTO trades (
            id, ticker, schwab_account, direction, option_type, strike,
            entry_price, entry_option_price, exit_price, exit_option_price,
            status, opened_at, closed_at, option_pnl_pct, option_pnl_dollars, exit_reason
        )
        VALUES ($1, 'SPX', 'Demo', 'bearish', 'put', 6050.00,
                6055.00, 2.50, 6000.00, 1.50,
                'closed', NOW(), NOW(), -40.0, -100.0, 'stop_loss')
    """,
        uuid4(),
    )

    # Insert breakeven trade
    await db.execute(
        """
        INSERT INTO trades (
            id, ticker, schwab_account, direction, option_type, strike,
            entry_price, entry_option_price, exit_price, exit_option_price,
            status, opened_at, closed_at, option_pnl_pct, option_pnl_dollars, exit_reason
        )
        VALUES ($1, 'SPX', 'Demo', 'bullish', 'call', 6020.00,
                6018.00, 3.00, 6020.00, 3.05,
                'closed', NOW(), NOW(), 1.7, 5.0, 'breakeven')
    """,
        uuid4(),
    )

    yield db


class TestGenerateDailyReport:
    """Tests for generate_daily_report method."""

    @pytest.mark.asyncio
    async def test_generates_report_with_trades(self, db_with_closed_trades):
        """Should generate report with correct statistics."""
        service = ReportingService(db_with_closed_trades)

        report = await service.generate_daily_report(date.today())

        assert report["total_trades"] == 3
        assert report["wins"] == 2  # target + breakeven (both have positive pnl)
        assert report["losses"] == 1
        assert report["breakevens"] == 1
        assert report["total_pnl_dollars"] == 55  # 150 - 100 + 5
        assert "win_rate" in report
        assert "profit_factor" in report

    @pytest.mark.asyncio
    async def test_returns_empty_report_for_no_trades(self, db):
        """Should return empty report when no trades exist."""
        service = ReportingService(db)

        report = await service.generate_daily_report(date.today())

        assert report["total_trades"] == 0
        assert report["message"] == "No trades today"

    @pytest.mark.asyncio
    async def test_uses_provided_date(self, db):
        """Should use the provided report date."""
        service = ReportingService(db)
        report_date = date(2024, 12, 15)

        report = await service.generate_daily_report(report_date)

        assert report["date"] == "2024-12-15"


class TestFormatReportForTts:
    """Tests for format_report_for_tts method."""

    def test_formats_report_with_trades(self):
        """Should format report with all statistics."""
        service = ReportingService(db_pool=None)
        report = {
            "total_trades": 5,
            "wins": 3,
            "losses": 1,
            "breakevens": 1,
            "win_rate": 75,
            "total_pnl_dollars": 250,
            "profit_factor": 2.5,
        }

        result = service.format_report_for_tts(report)

        assert "5 trades" in result
        assert "3 wins" in result
        assert "1 losses" in result
        assert "1 break even" in result
        assert "75 percent win rate" in result
        assert "250 dollars" in result
        assert "profit" in result

    def test_formats_loss_report(self):
        """Should format report with negative P&L."""
        service = ReportingService(db_pool=None)
        report = {
            "total_trades": 3,
            "wins": 1,
            "losses": 2,
            "breakevens": 0,
            "win_rate": 33,
            "total_pnl_dollars": -150,
            "profit_factor": 0.5,
        }

        result = service.format_report_for_tts(report)

        assert "loss" in result
        assert "150 dollars" in result

    def test_returns_no_trades_message(self):
        """Should return simple message for no trades."""
        service = ReportingService(db_pool=None)
        report = {"total_trades": 0}

        result = service.format_report_for_tts(report)

        assert result == "No trades completed today."


class TestFormatTradeOpenForTts:
    """Tests for format_trade_open_for_tts method."""

    @pytest.mark.asyncio
    async def test_formats_trade_open(self, db):
        """Should format trade open without confidence."""
        service = ReportingService(db)
        trade = {
            "option_type": "call",
            "strike": Decimal("6000"),
            "entry_option_price": Decimal("3.50"),
            "management_mode": "scalper",
        }

        result = await service.format_trade_open_for_tts(trade)

        assert "call" in result
        assert "6000" in result
        assert "3.50" in result
        assert "scalper" in result

    @pytest.mark.asyncio
    async def test_includes_confidence_when_available(self, db):
        """Should include confidence score when available."""
        service = ReportingService(db)

        # Create alert and confidence record
        alert_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alerts (id, ticker, source, direction, confidence, price, tv_alert_message)
            VALUES ($1, 'SPX', 'REV', 'bullish', 75, 6000.00, 'test')
        """,
            alert_id,
        )

        confidence_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alert_confidences (id, alert_id, raw_score, qualified_score)
            VALUES ($1, $2, 75, 85)
        """,
            confidence_id,
            alert_id,
        )

        trade = {
            "option_type": "call",
            "strike": Decimal("6000"),
            "entry_option_price": Decimal("3.50"),
            "management_mode": "runner",
            "confidence_id": confidence_id,
        }

        result = await service.format_trade_open_for_tts(trade)

        assert "Confidence 85" in result

    @pytest.mark.asyncio
    async def test_uses_default_mode(self, db):
        """Should use default mode when not specified."""
        service = ReportingService(db, default_mode="runner")
        trade = {
            "option_type": "put",
            "strike": Decimal("6050"),
            "entry_option_price": Decimal("2.80"),
        }

        result = await service.format_trade_open_for_tts(trade)

        assert "runner" in result


class TestFormatTradeCloseForTts:
    """Tests for format_trade_close_for_tts method."""

    def test_formats_winning_trade(self):
        """Should format winning trade close."""
        service = ReportingService(db_pool=None)
        trade = {
            "option_type": "call",
            "strike": Decimal("6000"),
            "exit_reason": "target",
            "option_pnl_pct": Decimal("50"),
            "option_pnl_dollars": Decimal("150"),
        }

        result = service.format_trade_close_for_tts(trade)

        assert "call" in result
        assert "6000" in result
        assert "target hit" in result
        assert "50 percent profit" in result
        assert "150 dollars" in result

    def test_formats_losing_trade(self):
        """Should format losing trade close."""
        service = ReportingService(db_pool=None)
        trade = {
            "option_type": "put",
            "strike": Decimal("6050"),
            "exit_reason": "stop_loss",
            "option_pnl_pct": Decimal("-30"),
            "option_pnl_dollars": Decimal("-90"),
        }

        result = service.format_trade_close_for_tts(trade)

        assert "put" in result
        assert "stop loss" in result
        assert "30 percent loss" in result
        assert "90 dollars" in result

    def test_formats_spx_target_exit(self):
        """Should format SPX target exit reason."""
        service = ReportingService(db_pool=None)
        trade = {
            "option_type": "call",
            "strike": Decimal("6000"),
            "exit_reason": "spx_target",
            "option_pnl_pct": Decimal("40"),
            "option_pnl_dollars": Decimal("120"),
        }

        result = service.format_trade_close_for_tts(trade)

        assert "S P X target hit" in result

    def test_formats_breakeven_exit(self):
        """Should format breakeven exit reason."""
        service = ReportingService(db_pool=None)
        trade = {
            "option_type": "call",
            "strike": Decimal("6000"),
            "exit_reason": "breakeven",
            "option_pnl_pct": Decimal("2"),
            "option_pnl_dollars": Decimal("6"),
        }

        result = service.format_trade_close_for_tts(trade)

        assert "break even stop" in result
