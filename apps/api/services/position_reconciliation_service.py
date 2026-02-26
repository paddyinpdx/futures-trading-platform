"""
Position Reconciliation Service

Compares IBKR portfolio positions against Keryx aggregate open+closing trades
to detect mismatches (orphaned positions, missing fills, etc.).
"""

from typing import TYPE_CHECKING, Optional

from domain.types import BrokerPositionDict, PositionMismatchDict
from repositories.base import DbConnection
from repositories.trades import TradeRepository

if TYPE_CHECKING:
    from brokers.ibkr.client import IBKRClient


class PositionReconciliationService:
    """Compares IBKR positions vs Keryx aggregate trades."""

    def __init__(self, db: DbConnection, ibkr_client: Optional["IBKRClient"] = None) -> None:
        self._trade_repo = TradeRepository(db)
        self._ibkr = ibkr_client

    async def check(self) -> list[PositionMismatchDict]:
        """Compare IBKR portfolio vs Keryx aggregate open+closing trades."""
        if not self._ibkr or not self._ibkr.is_connected():
            return []

        ibkr_positions = await self._ibkr.get_positions()
        keryx_aggregate = await self._trade_repo.get_aggregate_position_by_ticker()
        return self._compare(ibkr_positions, keryx_aggregate)

    def _compare(
        self,
        ibkr_positions: list[BrokerPositionDict],
        keryx_aggregate: dict[str, int],
    ) -> list[PositionMismatchDict]:
        """Pure comparison. Returns mismatches only."""
        # Build dict from IBKR: {"MES": 16} (quantity is already signed)
        ibkr_by_ticker: dict[str, int] = {}
        for p in ibkr_positions:
            ibkr_by_ticker[p["ticker"]] = p["quantity"]

        # Collect all tickers from both sides
        all_tickers = set(ibkr_by_ticker.keys()) | set(keryx_aggregate.keys())

        mismatches: list[PositionMismatchDict] = []
        for ticker in sorted(all_tickers):
            ibkr_qty = ibkr_by_ticker.get(ticker, 0)
            keryx_qty = keryx_aggregate.get(ticker, 0)
            if ibkr_qty != keryx_qty:
                mismatches.append(
                    PositionMismatchDict(
                        ticker=ticker,
                        ibkr_quantity=ibkr_qty,
                        keryx_quantity=keryx_qty,
                        difference=ibkr_qty - keryx_qty,
                    )
                )

        return mismatches
