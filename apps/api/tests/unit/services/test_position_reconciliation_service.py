"""
Unit tests for PositionReconciliationService._compare().

Tests the pure comparison function that detects position mismatches
between IBKR portfolio positions and Keryx aggregate trades.
"""

from domain.types import BrokerPositionDict
from services.position_reconciliation_service import PositionReconciliationService


def _make_ibkr_position(ticker: str, quantity: int) -> BrokerPositionDict:
    return BrokerPositionDict(
        ticker=ticker,
        quantity=quantity,
        avg_cost=0.0,
        unrealized_pnl=0.0,
    )


class TestCompare:
    """Tests for _compare() — pure position comparison."""

    def _service(self) -> PositionReconciliationService:
        """Create service with no DB or IBKR (only testing _compare)."""
        # _compare is a pure method that doesn't use self._ibkr or self._trade_repo
        return PositionReconciliationService.__new__(PositionReconciliationService)

    def test_no_mismatches_when_positions_match(self):
        """Matching positions → empty list."""
        svc = self._service()
        ibkr = [_make_ibkr_position("MES", 2)]
        keryx = {"MES": 2}

        result = svc._compare(ibkr, keryx)

        assert result == []

    def test_ibkr_only_ticker_is_mismatch(self):
        """Ticker in IBKR but not Keryx → mismatch with keryx_quantity=0."""
        svc = self._service()
        ibkr = [_make_ibkr_position("MES", 16)]
        keryx: dict[str, int] = {}

        result = svc._compare(ibkr, keryx)

        assert len(result) == 1
        assert result[0]["ticker"] == "MES"
        assert result[0]["ibkr_quantity"] == 16
        assert result[0]["keryx_quantity"] == 0
        assert result[0]["difference"] == 16

    def test_keryx_only_ticker_is_mismatch(self):
        """Ticker in Keryx but not IBKR → mismatch with ibkr_quantity=0."""
        svc = self._service()
        ibkr: list[BrokerPositionDict] = []
        keryx = {"MES": 4}

        result = svc._compare(ibkr, keryx)

        assert len(result) == 1
        assert result[0]["ticker"] == "MES"
        assert result[0]["ibkr_quantity"] == 0
        assert result[0]["keryx_quantity"] == 4
        assert result[0]["difference"] == -4

    def test_quantity_mismatch(self):
        """Same ticker, different quantities → mismatch."""
        svc = self._service()
        ibkr = [_make_ibkr_position("MES", 16)]
        keryx = {"MES": 2}

        result = svc._compare(ibkr, keryx)

        assert len(result) == 1
        assert result[0]["ibkr_quantity"] == 16
        assert result[0]["keryx_quantity"] == 2
        assert result[0]["difference"] == 14

    def test_short_positions_negative(self):
        """Short positions reported as negative quantities."""
        svc = self._service()
        ibkr = [_make_ibkr_position("MES", -3)]
        keryx = {"MES": -3}

        result = svc._compare(ibkr, keryx)

        assert result == []

    def test_short_mismatch(self):
        """Short position mismatch."""
        svc = self._service()
        ibkr = [_make_ibkr_position("MES", -5)]
        keryx = {"MES": -2}

        result = svc._compare(ibkr, keryx)

        assert len(result) == 1
        assert result[0]["difference"] == -3  # -5 - (-2) = -3

    def test_multiple_tickers_mixed(self):
        """Multiple tickers: one matching, one mismatched, one orphaned."""
        svc = self._service()
        ibkr = [
            _make_ibkr_position("MES", 4),
            _make_ibkr_position("MNQ", 2),
            _make_ibkr_position("ES", 1),  # orphaned — not in Keryx
        ]
        keryx = {"MES": 4, "MNQ": 3}  # MES matches, MNQ doesn't

        result = svc._compare(ibkr, keryx)

        # Sorted by ticker: ES (orphan), MNQ (mismatch). MES matches.
        assert len(result) == 2
        assert result[0]["ticker"] == "ES"
        assert result[0]["ibkr_quantity"] == 1
        assert result[0]["keryx_quantity"] == 0
        assert result[1]["ticker"] == "MNQ"
        assert result[1]["ibkr_quantity"] == 2
        assert result[1]["keryx_quantity"] == 3

    def test_both_empty_no_mismatches(self):
        """No positions on either side → no mismatches."""
        svc = self._service()

        result = svc._compare([], {})

        assert result == []

    def test_zero_ibkr_vs_nonzero_keryx(self):
        """IBKR reports 0 for a ticker while Keryx has positions."""
        svc = self._service()
        ibkr = [_make_ibkr_position("MES", 0)]
        keryx = {"MES": 2}

        result = svc._compare(ibkr, keryx)

        assert len(result) == 1
        assert result[0]["difference"] == -2
