"""
Unit tests for TVID-aware webhook alert parser (extract_ticker).

Tests the webhook parser's ability to correctly extract tickers
from alert messages both with and without TVID field.

Note: These are pure unit tests that import the webhook parser directly,
avoiding the Docker container requirement of the webhook test conftest.
"""

import sys
from pathlib import Path

import pytest

pydantic = pytest.importorskip("pydantic", reason="pydantic required")

# Add webhook app to path so we can import alert_parser directly
sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "webhook"))

from alert_parser import extract_source, extract_ticker


class TestExtractTickerWithTvid:
    """extract_ticker must return correct ticker whether TVID is present or not."""

    def test_legacy_sup(self):
        assert extract_ticker("SUP|MES!|6880|6920") == "MES"

    def test_tvid_sup(self):
        assert extract_ticker("SUP|384729|MES!|6880|6920") == "MES"

    def test_legacy_rev(self):
        assert extract_ticker("REV|MES|bullish|Pinbar|6050") == "MES"

    def test_tvid_rev(self):
        assert extract_ticker("REV|123456|MES|bullish|Pinbar|6050") == "MES"

    def test_legacy_fvgrev(self):
        assert extract_ticker("FVGREV|SPX|bullish|6911|reason|6905|6875|6900|09:45") == "SPX"

    def test_tvid_fvgrev(self):
        assert extract_ticker("FVGREV|192837|SPX|bullish|6911|reason|6905|6875|6900|09:45") == "SPX"

    def test_legacy_mnq(self):
        assert extract_ticker("RES|MNQ1!|21000|21050") == "MNQ"

    def test_tvid_mnq(self):
        assert extract_ticker("RES|654321|MNQ1!|21000|21050") == "MNQ"

    def test_legacy_fvgnew(self):
        assert extract_ticker("FVGNEW|MES!|demand|6045|6040") == "MES"

    def test_tvid_fvgnew(self):
        assert extract_ticker("FVGNEW|111222|MES!|demand|6045|6040") == "MES"


class TestExtractSourceUnaffected:
    """TVID does not affect source extraction (always parts[0])."""

    def test_source_with_tvid(self):
        assert extract_source("SUP|384729|MES|6880|6920") == "SUP"

    def test_source_without_tvid(self):
        assert extract_source("SUP|MES|6880|6920") == "SUP"

    def test_rev_source_with_tvid(self):
        assert extract_source("REV|123456|MES|bullish|Pinbar|6050") == "REV"
