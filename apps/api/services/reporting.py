"""
Reporting Service

Handles daily report generation and TTS formatting for trade events.

Extracted from TradeManager to provide clean, testable reporting logic.
"""

from datetime import date
from decimal import Decimal

import asyncpg
import pytz

from utils.logger import log_info


class ReportingService:
    """
    Service for generating reports and formatting TTS announcements.

    Handles:
    - Daily trading report generation
    - TTS formatting for trade events
    """

    def __init__(
        self,
        db_pool: asyncpg.Pool,
        timezone: str = "America/Los_Angeles",
    ):
        """
        Initialize the reporting service.

        Args:
            db_pool: asyncpg connection pool for database queries
            timezone: Timezone for date calculations
        """
        self.db = db_pool
        self.tz = pytz.timezone(timezone)

    async def generate_daily_report(self, report_date: date = None) -> dict:
        """
        Generate daily trading report.

        Args:
            report_date: Date to generate report for (defaults to today)

        Returns:
            Dict containing report data with keys:
            - date, total_trades, live_trades, demo_trades
            - wins, losses, breakevens, win_rate
            - total_pnl_pct, total_pnl_dollars
            - avg_win_pct, avg_loss_pct, profit_factor
            - largest_win_pct, largest_loss_pct
        """
        if report_date is None:
            report_date = date.today()

        trades = await self.db.fetch(
            """
            SELECT *
            FROM trades
            WHERE DATE(opened_at AT TIME ZONE $1) = $2
              AND status = 'closed'
        """,
            str(self.tz),
            report_date,
        )

        if not trades:
            return {
                "date": report_date.isoformat(),
                "total_trades": 0,
                "message": "No trades today",
            }

        # Categorize trades
        wins = [t for t in trades if t["option_pnl_pct"] > 0]
        breakevens = [t for t in trades if t["exit_reason"] == "breakeven"]
        losses = [t for t in trades if t["option_pnl_pct"] <= 0 and t["exit_reason"] != "breakeven"]

        # Count live vs demo trades
        live_trades = [t for t in trades if t.get("live", False)]
        demo_trades = [t for t in trades if not t.get("live", False)]

        total_pnl_pct = sum(t["option_pnl_pct"] for t in trades)
        total_pnl_dollars = sum(t["option_pnl_dollars"] for t in trades)

        # Avg win/loss excludes breakevens
        avg_win = sum(t["option_pnl_pct"] for t in wins) / len(wins) if wins else Decimal("0")
        avg_loss = (
            sum(t["option_pnl_pct"] for t in losses) / len(losses) if losses else Decimal("0")
        )

        # Profit factor based on wins vs actual losses
        gross_wins = sum(t["option_pnl_pct"] for t in wins)
        gross_losses = abs(sum(t["option_pnl_pct"] for t in losses))
        profit_factor = round(float(gross_wins / gross_losses), 2) if gross_losses > 0 else 999.99

        # Win rate excludes breakevens
        decisions = len(wins) + len(losses)
        win_rate = round(100 * len(wins) / decisions) if decisions > 0 else 0

        report = {
            "date": report_date.isoformat(),
            "total_trades": len(trades),
            "live_trades": len(live_trades),
            "demo_trades": len(demo_trades),
            "wins": len(wins),
            "losses": len(losses),
            "breakevens": len(breakevens),
            "total_pnl_pct": round(float(total_pnl_pct)),
            "total_pnl_dollars": round(float(total_pnl_dollars)),
            "win_rate": win_rate,
            "avg_win_pct": round(float(avg_win)),
            "avg_loss_pct": round(float(avg_loss)),
            "profit_factor": profit_factor,
            "largest_win_pct": round(float(max(t["option_pnl_pct"] for t in trades))),
            "largest_loss_pct": round(float(min(t["option_pnl_pct"] for t in trades))),
        }

        # Store report in database
        await self._store_report(report_date, report)

        log_info(
            f"Daily report: {report['total_trades']} trades, "
            f"{report['win_rate']}% win rate, "
            f"{report['breakevens']} break evens, "
            f"${report['total_pnl_dollars']:+.2f} P&L"
        )

        return report

    async def _store_report(self, report_date: date, report: dict) -> None:
        """Store report in daily_reports table."""
        await self.db.execute(
            """
            INSERT INTO daily_reports (
                report_date, total_trades, wins, losses, breakevens, win_rate,
                total_pnl_pct, total_pnl_dollars, avg_win_pct, avg_loss_pct,
                profit_factor, largest_win_pct, largest_loss_pct
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
            ON CONFLICT (report_date) DO UPDATE SET
                total_trades = $2,
                wins = $3,
                losses = $4,
                breakevens = $5,
                win_rate = $6,
                total_pnl_pct = $7,
                total_pnl_dollars = $8,
                avg_win_pct = $9,
                avg_loss_pct = $10,
                profit_factor = $11,
                largest_win_pct = $12,
                largest_loss_pct = $13,
                generated_at = NOW()
        """,
            report_date,
            report["total_trades"],
            report["wins"],
            report["losses"],
            report["breakevens"],
            Decimal(str(report["win_rate"])),
            Decimal(str(report["total_pnl_pct"])),
            Decimal(str(report["total_pnl_dollars"])),
            Decimal(str(report["avg_win_pct"])),
            Decimal(str(report["avg_loss_pct"])),
            Decimal(str(report["profit_factor"])),
            Decimal(str(report["largest_win_pct"])),
            Decimal(str(report["largest_loss_pct"])),
        )

    def format_report_for_tts(self, report: dict) -> str:
        """
        Format daily report for TTS announcement.

        Args:
            report: Report dict from generate_daily_report

        Returns:
            TTS-friendly string
        """
        if report.get("total_trades", 0) == 0:
            return "No trades completed today."

        pnl_word = "profit" if report["total_pnl_dollars"] >= 0 else "loss"
        be_text = f"{report['breakevens']} break even, " if report.get("breakevens", 0) > 0 else ""

        return (
            f"Daily summary. {report['total_trades']} trades. "
            f"{report['wins']} wins, {report['losses']} losses, {be_text}"
            f"{report['win_rate']:.0f} percent win rate. "
            f"Total {pnl_word}: {abs(report['total_pnl_dollars']):.0f} dollars. "
            f"Profit factor: {report['profit_factor']:.1f}."
        )

    async def format_trade_open_for_tts(self, trade: dict) -> str:
        """
        Format trade open for TTS announcement.

        Args:
            trade: Trade dict with keys: option_type, strike, entry_option_price,
                   trade_alert_confidence_id
                   For futures: ticker, direction, entry_price

        Returns:
            TTS-friendly string
        """
        # Fetch confidence if this trade has a trade_alert_confidence_id
        confidence_text = ""
        if trade.get("trade_alert_confidence_id"):
            confidence_row = await self.db.fetchrow(
                """
                SELECT qualified_score FROM trade_alert_confidences WHERE id = $1
            """,
                trade["trade_alert_confidence_id"],
            )
            if confidence_row:
                confidence_text = f"Confidence {confidence_row['qualified_score']}. "

        # Branch on instrument type for TTS formatting
        instrument_type = trade.get("instrument_type", "option")
        if instrument_type == "future":
            ticker = trade.get("ticker", "futures")
            direction = trade.get("direction", "")
            entry_price = trade.get("entry_price", 0)
            return f"Opened {ticker} {direction} at {entry_price:.2f}. {confidence_text}"
        else:
            # Options formatting
            return (
                f"Opened {trade['option_type']} at {trade['strike']:.0f} strike "
                f"for {trade['entry_option_price']:.2f} dollars. "
                f"{confidence_text}"
            )

    def format_trade_close_for_tts(self, trade: dict) -> str:
        """
        Format trade close for TTS announcement.

        Args:
            trade: Trade dict with keys: option_type, strike, exit_reason,
                   option_pnl_pct, option_pnl_dollars
                   For futures: ticker, direction

        Returns:
            TTS-friendly string
        """
        pnl_word = "profit" if trade["option_pnl_dollars"] >= 0 else "loss"

        reason_map = {
            "target": "target hit",
            "stop_loss": "stop loss",
            "breakeven": "break even stop",
            "trailing_stop": "trailing stop",
            "eod_close": "end of day",
            "eod_risk": "E O D risk close",
            "settlement": "settlement",
            "direction_change": "direction change",
            "manual": "manually closed",
            "spx_target": "S P X target hit",
            "spx_stop": "S P X stop loss",
            "spx_breakeven": "S P X break even stop",
            "option_price_target": "option price target",
            "option_price_stop": "option price stop",
            # EMA exit reasons (dynamically generated as lost_5m{period}ema)
            "lost_5m8ema": "lost the 5 minute 8 E M A",
            "lost_5m21ema": "lost the 5 minute 21 E M A",
            "lost_ema": "lost the E M A",
        }
        reason_text = reason_map.get(trade["exit_reason"], trade["exit_reason"])

        # Fallback for any EMA exit reason not in map (e.g., lost_5m13ema)
        if reason_text == trade["exit_reason"] and trade["exit_reason"].startswith("lost_"):
            if "ema" in trade["exit_reason"].lower():
                reason_text = "lost the 5 minute E M A"

        # Branch on instrument type for TTS formatting
        instrument_type = trade.get("instrument_type", "option")
        if instrument_type == "future":
            ticker = trade.get("ticker", "futures")
            direction = trade.get("direction", "")
            return (
                f"Closed {ticker} {direction}. "
                f"{reason_text}. "
                f"{abs(trade['option_pnl_pct']):.0f} percent {pnl_word}. "
                f"{abs(trade['option_pnl_dollars']):.0f} dollars."
            )
        else:
            # Options formatting (original)
            return (
                f"Closed {trade['option_type']} at {trade['strike']:.0f}. "
                f"{reason_text}. "
                f"{abs(trade['option_pnl_pct']):.0f} percent {pnl_word}. "
                f"{abs(trade['option_pnl_dollars']):.0f} dollars."
            )
