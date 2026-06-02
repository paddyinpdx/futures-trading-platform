"""Unit tests for the per-source direction-change close-matrix resolver.

Each trade-opening source owns its "close row" on its alert-type config
(`closes_<other>` booleans); a source always closes its own opposing trades
(hardcoded). If an opener faces an opposing open trade it may NOT close, the
open is skipped (`find_blocking_source` returns the blocker).

Default precedence (LRCTAG > HTFPVTSWP > FVGREV):
  opener     | may close
  ───────────|──────────────────────────────
  FVGREV     | {FVGREV}                       (yields to both HTF sources)
  LRCTAG     | {LRCTAG, FVGREV, HTFPVTSWP}    (closes everything)
  HTFPVTSWP  | {HTFPVTSWP, FVGREV}            (yields to LRCTAG)
  manual     | None  → close-all fallback
"""

from __future__ import annotations

import pytest

pytest.importorskip("pydantic", reason="pydantic required")

from schemas.trading_profiles import AlertTypesSettings
from services.trading._dir_change_filter import (
    closeable_opposing_sources,
    dir_change_exit_reason,
    find_blocking_source,
)


@pytest.fixture
def alert_types() -> AlertTypesSettings:
    return AlertTypesSettings()


class TestCloseableOpposingSources:
    def test_fvgrev_closes_only_own_by_default(self, alert_types):
        assert closeable_opposing_sources("FVGREV", alert_types) == frozenset({"FVGREV"})

    def test_lrctag_closes_everything_by_default(self, alert_types):
        assert closeable_opposing_sources("LRCTAG", alert_types) == frozenset(
            {"LRCTAG", "FVGREV", "HTFPVTSWP"}
        )

    def test_htfpvtswp_closes_fvgrev_but_yields_to_lrctag(self, alert_types):
        assert closeable_opposing_sources("HTFPVTSWP", alert_types) == frozenset(
            {"HTFPVTSWP", "FVGREV"}
        )

    def test_manual_or_unknown_returns_none_close_all(self, alert_types):
        assert closeable_opposing_sources("MANUAL", alert_types) is None
        assert closeable_opposing_sources(None, alert_types) is None

    def test_custom_row_is_honored(self):
        # Flip FVGREV's row so it may close LRCTAG.
        at = AlertTypesSettings.model_validate({"fvgrev": {"enabled": True, "closes_lrctag": True}})
        assert "LRCTAG" in closeable_opposing_sources("FVGREV", at)
        assert "HTFPVTSWP" not in closeable_opposing_sources("FVGREV", at)


class TestFindBlockingSource:
    def test_fvgrev_blocked_by_opposing_lrctag(self, alert_types):
        closeable = closeable_opposing_sources("FVGREV", alert_types)
        assert find_blocking_source(closeable, ["LRCTAG"]) == "LRCTAG"

    def test_fvgrev_blocked_by_opposing_htfpvtswp(self, alert_types):
        closeable = closeable_opposing_sources("FVGREV", alert_types)
        assert find_blocking_source(closeable, ["HTFPVTSWP"]) == "HTFPVTSWP"

    def test_lrctag_not_blocked_by_fvgrev(self, alert_types):
        closeable = closeable_opposing_sources("LRCTAG", alert_types)
        assert find_blocking_source(closeable, ["FVGREV"]) is None

    def test_htfpvtswp_yields_to_lrctag(self, alert_types):
        closeable = closeable_opposing_sources("HTFPVTSWP", alert_types)
        assert find_blocking_source(closeable, ["LRCTAG"]) == "LRCTAG"
        # ...but closes opposing FVGREV without blocking.
        assert find_blocking_source(closeable, ["FVGREV"]) is None

    def test_same_source_never_blocks(self, alert_types):
        closeable = closeable_opposing_sources("FVGREV", alert_types)
        assert find_blocking_source(closeable, ["FVGREV"]) is None

    def test_close_all_never_blocks(self):
        assert find_blocking_source(None, ["LRCTAG", "HTFPVTSWP"]) is None

    def test_non_trade_opening_opposing_is_ignored(self, alert_types):
        # A manual/unknown opposing trade neither blocks nor is matrix-closed.
        closeable = closeable_opposing_sources("FVGREV", alert_types)
        assert find_blocking_source(closeable, ["MANUAL", None]) is None

    def test_first_blocker_wins(self, alert_types):
        closeable = closeable_opposing_sources("FVGREV", alert_types)
        assert find_blocking_source(closeable, ["FVGREV", "LRCTAG"]) == "LRCTAG"


class TestExitReason:
    @pytest.mark.parametrize(
        "source,expected",
        [
            ("FVGREV", "fvgrev_direction_change"),
            ("LRCTAG", "lrctag_direction_change"),
            ("HTFPVTSWP", "htfpvtswp_direction_change"),
            ("MANUAL", "direction_change"),
            (None, "direction_change"),
        ],
    )
    def test_exit_reason_per_source(self, source, expected):
        assert dir_change_exit_reason(source) == expected
