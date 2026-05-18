"""B8a — wrong-side limit guard in POST /trades/manual (limit path).

Tests the pure helper `is_marketable_limit`. The router calls it before
delegating to `create_limit_order_for_manual_trade`; rejecting a marketable
limit prevents the operator's stop/TP — sized as ± points from the typed
limit — from spawning on the wrong side of the actual fill (the bug that
manifested on trade 75f677d9 on 2026-05-18).
"""

from __future__ import annotations

import pytest

from routers.trading import is_marketable_limit


class TestIsMarketableLimit:
    @pytest.mark.parametrize(
        "limit_price,current_price",
        [
            (6000.0, 5995.0),  # BUY LMT above market → fills immediately
            (6000.0, 6000.0),  # exactly at market → fills immediately
        ],
    )
    def test_long_at_or_above_market_is_marketable(self, limit_price, current_price):
        assert is_marketable_limit("long", limit_price, current_price) is True

    def test_long_below_market_is_not_marketable(self):
        # Correct side for a long limit: wait for a dip below current.
        assert is_marketable_limit("long", 5990.0, 6000.0) is False

    @pytest.mark.parametrize(
        "limit_price,current_price",
        [
            (5990.0, 6000.0),  # SELL LMT below market → fills immediately
            (6000.0, 6000.0),  # exactly at market → fills immediately
        ],
    )
    def test_short_at_or_below_market_is_marketable(self, limit_price, current_price):
        assert is_marketable_limit("short", limit_price, current_price) is True

    def test_short_above_market_is_not_marketable(self):
        # Correct side for a short limit: wait for a rally above current.
        assert is_marketable_limit("short", 6010.0, 6000.0) is False

    def test_missing_current_price_fails_open(self):
        # Test env / pre-market without a cached price → don't block the operator.
        assert is_marketable_limit("long", 6000.0, None) is False
        assert is_marketable_limit("short", 6000.0, None) is False

    def test_unknown_direction_does_not_block(self):
        # Defensive: if direction is anything other than long/short, fall through.
        # Schema validation already constrains direction to {long, short}; the
        # guard should not panic on unexpected values reaching it.
        assert is_marketable_limit("bullish", 6000.0, 6000.0) is False
