"""
Unit tests for config/loader.py — FOMC date loading.
"""

from datetime import date
from unittest.mock import patch

from config.loader import load_fomc_dates


class TestLoadFomcDates:
    """Tests for load_fomc_dates()."""

    def setup_method(self):
        """Reset module-level cache before each test."""
        import config.loader

        config.loader._fomc_dates = None

    def teardown_method(self):
        """Reset module-level cache after each test."""
        import config.loader

        config.loader._fomc_dates = None

    def test_returns_set_of_dates(self):
        """load_fomc_dates() returns a set of date objects."""
        result = load_fomc_dates()
        assert isinstance(result, set)
        for d in result:
            assert isinstance(d, date)

    def test_loads_known_fomc_dates(self):
        """Verifies known 2026 FOMC dates are loaded from config."""
        result = load_fomc_dates()
        # From system.yml: 2026-01-28 is an FOMC date
        assert date(2026, 1, 28) in result
        # From system.yml: 2026-03-18 is an FOMC date
        assert date(2026, 3, 18) in result

    def test_non_fomc_date_not_in_set(self):
        """A random date should not be in the FOMC set."""
        result = load_fomc_dates()
        assert date(2026, 2, 15) not in result

    def test_caches_after_first_call(self):
        """Second call returns cached result without re-reading YAML."""
        import config.loader

        first = load_fomc_dates()
        # After first call, cache should be populated
        assert config.loader._fomc_dates is not None
        second = load_fomc_dates()
        assert first is second  # Same object (cached)

    def test_returns_empty_set_when_no_config(self):
        """Returns empty set when config file doesn't exist."""
        with patch("os.path.exists", return_value=False):
            result = load_fomc_dates()
        assert result == set()

    def test_expected_count(self):
        """system.yml has 16 FOMC dates for 2026 (8 meetings x 2 days)."""
        result = load_fomc_dates()
        assert len(result) == 16
