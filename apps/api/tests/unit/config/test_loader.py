"""
Unit tests for config/loader.py — FOMC date loading.
"""

from datetime import date

from config.loader import FOMC_DATES_2026, load_fomc_dates


class TestLoadFomcDates:
    """Tests for load_fomc_dates() and FOMC_DATES_2026 constant."""

    def test_returns_frozenset_of_dates(self):
        """load_fomc_dates() returns a frozenset of date objects."""
        result = load_fomc_dates()
        assert isinstance(result, frozenset)
        for d in result:
            assert isinstance(d, date)

    def test_loads_known_fomc_dates(self):
        """Verifies known 2026 FOMC dates are present."""
        result = load_fomc_dates()
        assert date(2026, 1, 28) in result
        assert date(2026, 3, 18) in result

    def test_non_fomc_date_not_in_set(self):
        """A random date should not be in the FOMC set."""
        result = load_fomc_dates()
        assert date(2026, 2, 15) not in result

    def test_same_object_every_call(self):
        """Returns the same frozenset constant every time."""
        first = load_fomc_dates()
        second = load_fomc_dates()
        assert first is second
        assert first is FOMC_DATES_2026

    def test_expected_count(self):
        """8 FOMC decision dates for 2026 (day 2 of each meeting only)."""
        result = load_fomc_dates()
        assert len(result) == 8
