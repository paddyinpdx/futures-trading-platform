"""Tests for CME equity index futures roll calendar."""

from datetime import date

from utils.roll_calendar import (
    crosses_roll_window,
    get_contract_for_date,
    get_roll_windows,
)


class TestGetRollWindows:
    def test_four_windows_per_year(self):
        windows = get_roll_windows(2026)
        assert len(windows) == 4

    def test_march_2026_roll(self):
        """March 2026: 3rd Friday = Mar 20, roll Monday = Mar 16."""
        windows = get_roll_windows(2026)
        march = windows[0]
        assert march.expiration == date(2026, 3, 20)
        assert march.roll_monday == date(2026, 3, 16)
        assert march.window_start == date(2026, 3, 13)  # Friday before
        assert march.window_end == date(2026, 3, 16)
        assert march.old_month_code == "H"
        assert march.new_month_code == "M"

    def test_all_expirations_are_fridays(self):
        for year in (2025, 2026, 2027):
            for w in get_roll_windows(year):
                assert w.expiration.weekday() == 4, f"Expiration {w.expiration} is not a Friday"

    def test_all_roll_mondays_are_mondays(self):
        for year in (2025, 2026, 2027):
            for w in get_roll_windows(year):
                assert w.roll_monday.weekday() == 0, f"Roll date {w.roll_monday} is not a Monday"

    def test_month_code_transitions(self):
        windows = get_roll_windows(2026)
        transitions = [(w.old_month_code, w.new_month_code) for w in windows]
        assert transitions == [("H", "M"), ("M", "U"), ("U", "Z"), ("Z", "H")]


class TestGetContractForDate:
    def test_before_march_roll(self):
        assert get_contract_for_date(date(2026, 1, 15)) == "H"
        assert get_contract_for_date(date(2026, 3, 14)) == "H"

    def test_after_march_roll(self):
        assert get_contract_for_date(date(2026, 3, 16)) == "M"
        assert get_contract_for_date(date(2026, 3, 17)) == "M"

    def test_after_june_roll(self):
        assert get_contract_for_date(date(2026, 6, 16)) == "U"

    def test_after_december_roll(self):
        # After Dec 2026 roll, next front month is H (March 2027)
        assert get_contract_for_date(date(2026, 12, 15)) == "H"


class TestCrossesRollWindow:
    def test_clean_range(self):
        assert crosses_roll_window(date(2026, 3, 17), date(2026, 4, 1)) is None

    def test_range_touching_window_start(self):
        result = crosses_roll_window(date(2026, 2, 1), date(2026, 3, 13))
        assert result is not None
        assert result[0].old_month_code == "H"

    def test_range_spanning_window(self):
        result = crosses_roll_window(date(2026, 2, 1), date(2026, 4, 1))
        assert result is not None
        assert len(result) == 1

    def test_range_between_rolls(self):
        assert crosses_roll_window(date(2026, 3, 17), date(2026, 6, 11)) is None

    def test_range_spanning_two_rolls(self):
        result = crosses_roll_window(date(2026, 3, 1), date(2026, 7, 1))
        assert result is not None
        assert len(result) == 2
