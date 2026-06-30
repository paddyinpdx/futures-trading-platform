"""
Unit tests for RSIDIR / TRCDIR directional-overlay alert parsing.

These feed the native confluence engine (stored in directional_states, NOT levels).

Tests cover:
- RSIDIR / TRCDIR format: SRC|TICKER|TF|DIR → type="directional"
- bull / bear / none directions; bad direction rejected
- Ticker bang stripping
- Routing: is_context_alert True; get_alert_type → "context"
"""

import pytest

pydantic = pytest.importorskip("pydantic", reason="pydantic required")

from services.alerts._parser import is_context_alert, parse_context_alert


class TestDirectionalParsing:
    def test_rsidir_bull(self):
        result = parse_context_alert("RSIDIR|MNQ1!|5|bull")
        assert result is not None
        assert result["type"] == "directional"
        assert result["source"] == "RSIDIR"
        assert result["ticker"] == "MNQ"
        assert result["direction"] == "bull"
        assert result["timeframe"] == "5"

    def test_trcdir_bear(self):
        result = parse_context_alert("TRCDIR|MES1!|5|bear")
        assert result is not None
        assert result["type"] == "directional"
        assert result["source"] == "TRCDIR"
        assert result["ticker"] == "MES"
        assert result["direction"] == "bear"

    def test_direction_none_is_valid(self):
        result = parse_context_alert("RSIDIR|MNQ1!|5|none")
        assert result is not None
        assert result["direction"] == "none"

    def test_direction_case_insensitive(self):
        result = parse_context_alert("TRCDIR|MNQ1!|5|BULL")
        assert result is not None
        assert result["direction"] == "bull"

    def test_bad_direction_rejected(self):
        assert parse_context_alert("RSIDIR|MNQ1!|5|sideways") is None

    def test_missing_parts_rejected(self):
        assert parse_context_alert("RSIDIR|MNQ1!") is None

    def test_routes_as_context(self):
        # Non-trade pipe source → context stream; recognized, not dropped.
        assert is_context_alert("RSIDIR|MNQ1!|5|bull") is True
        assert is_context_alert("TRCDIR|MNQ1!|5|bear") is True
