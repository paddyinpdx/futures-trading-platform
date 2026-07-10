"""normalize_chart_tf — TV stamps chart TF two ways; alert_observations stores one."""

from constants.indicators import normalize_chart_tf


def test_label_form_maps_to_resolution_string():
    assert normalize_chart_tf("1m") == "1"
    assert normalize_chart_tf("5m") == "5"
    assert normalize_chart_tf("1H") == "60"
    assert normalize_chart_tf("4H") == "240"


def test_bare_resolution_passes_through():
    assert normalize_chart_tf("1") == "1"
    assert normalize_chart_tf("5") == "5"
    assert normalize_chart_tf("60") == "60"


def test_empty_and_whitespace_are_none():
    assert normalize_chart_tf(None) is None
    assert normalize_chart_tf("") is None
    assert normalize_chart_tf("  ") is None


def test_surrounding_whitespace_is_trimmed():
    assert normalize_chart_tf(" 1m ") == "1"
