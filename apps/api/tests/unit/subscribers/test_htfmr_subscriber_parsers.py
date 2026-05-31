"""Unit tests for HTFMRSetupSubscriber payload parsers.

The subscriber extracts side + slope_dir from raw alert messages because
the existing event types don't surface those fields. These helpers are
pure functions over event.message — fast unit-testable, no DB or bus.
"""

from __future__ import annotations

from datetime import datetime, timezone


from events import TradeAlertStoredEvent
from subscribers.htfmr_subscriber import _extract_side, _extract_slope_dir


def _event(source: str, *, message: str, direction: str = "bearish") -> TradeAlertStoredEvent:
    return TradeAlertStoredEvent(
        alert_id="00000000-0000-0000-0000-000000000001",
        ticker="MNQ",
        source=source,
        message=message,
        direction=direction,
        price=30000.0,
        icons="↺",
        timestamp=datetime(2026, 5, 29, 14, 0, 0, tzinfo=timezone.utc),
    )


class TestExtractSide:
    def test_lrctag_upper(self):
        e = _event(
            "LRCTAG",
            message="LRCTAG|MNQ1!|bearish|30448.26|upper|1.5|60|trend|bull",
            direction="bearish",
        )
        assert _extract_side(e) == "upper"

    def test_lrctag_lower(self):
        e = _event(
            "LRCTAG",
            message="LRCTAG|MNQ1!|bullish|29800.50|lower|1.5|60|trend|bear",
            direction="bullish",
        )
        assert _extract_side(e) == "lower"

    def test_lrctag_truncated_returns_none(self):
        e = _event("LRCTAG", message="LRCTAG|MNQ1!|bearish", direction="bearish")
        assert _extract_side(e) is None

    def test_lrctag_bad_side_returns_none(self):
        e = _event(
            "LRCTAG",
            message="LRCTAG|MNQ1!|bearish|30000|sideways|1.5|60|trend|bull",
            direction="bearish",
        )
        assert _extract_side(e) is None

    def test_htfpvtswp_bullish_is_lower(self):
        e = _event(
            "HTFPVTSWP",
            message="HTFPVTSWP|abc123|MNQ1!|bullish|29812.0|1h",
            direction="bullish",
        )
        assert _extract_side(e) == "lower"

    def test_htfpvtswp_bearish_is_upper(self):
        e = _event(
            "HTFPVTSWP",
            message="HTFPVTSWP|abc123|MNQ1!|bearish|30137.5|1h",
            direction="bearish",
        )
        assert _extract_side(e) == "upper"


class TestExtractSlopeDir:
    def test_lrctag_bull(self):
        e = _event(
            "LRCTAG",
            message="LRCTAG|MNQ1!|bearish|30448.26|upper|1.5|60|trend|bull",
        )
        assert _extract_slope_dir(e) == "bull"

    def test_lrctag_bear(self):
        e = _event(
            "LRCTAG",
            message="LRCTAG|MNQ1!|bullish|29800.50|lower|1.5|60|trend|bear",
        )
        assert _extract_slope_dir(e) == "bear"

    def test_lrctag_flat(self):
        e = _event(
            "LRCTAG",
            message="LRCTAG|MNQ1!|bearish|30000|upper|1.5|60|trend|flat",
        )
        assert _extract_slope_dir(e) == "flat"

    def test_lrctag_short_payload_returns_none(self):
        e = _event(
            "LRCTAG",
            message="LRCTAG|MNQ1!|bearish|30000|upper",
        )
        assert _extract_slope_dir(e) is None

    def test_htfpvtswp_returns_none_regardless(self):
        e = _event(
            "HTFPVTSWP",
            message="HTFPVTSWP|abc|MNQ1!|bearish|30000|1h",
        )
        assert _extract_slope_dir(e) is None
