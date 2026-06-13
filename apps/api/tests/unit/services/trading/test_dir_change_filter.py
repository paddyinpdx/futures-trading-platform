"""Unit tests for the per-source direction-change close-matrix resolver.

Each trade-opening source owns its "close row" on its alert-type config
(`closes_<other>` booleans); a source always closes its own opposing trades
(hardcoded). If an opener faces an opposing open trade it may NOT close, the
open is skipped (`find_blocking_source` returns the blocker).

FVGREV + FVGCBO are ONE single-directional FVG book — each always closes BOTH
opposing FVG directions (hardcoded), and FVGCBO mirrors FVGREV's HTF-yield row.

Default precedence (LRCTAG > HTFPVTSWP > FVG family; EMATAG independent book):
  opener     | may close
  ───────────|──────────────────────────────────────
  FVGREV     | {FVGREV, FVGCBO}                       (yields to both HTF sources)
  FVGCBO     | {FVGREV, FVGCBO}                       (same as FVGREV)
  LRCTAG     | {LRCTAG, FVGREV, FVGCBO, HTFPVTSWP}    (closes everything)
  HTFPVTSWP  | {HTFPVTSWP, FVGREV, FVGCBO}            (yields to LRCTAG)
  EMATAG     | {EMATAG}                               (independent book by default)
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
    def test_fvgrev_closes_whole_fvg_book_by_default(self, alert_types):
        assert closeable_opposing_sources("FVGREV", alert_types) == frozenset({"FVGREV", "FVGCBO"})

    def test_fvgcbo_mirrors_fvgrev(self, alert_types):
        assert closeable_opposing_sources("FVGCBO", alert_types) == frozenset({"FVGREV", "FVGCBO"})

    def test_lrctag_closes_everything_by_default(self, alert_types):
        assert closeable_opposing_sources("LRCTAG", alert_types) == frozenset(
            {"LRCTAG", "FVGREV", "FVGCBO", "HTFPVTSWP"}
        )

    def test_htfpvtswp_closes_fvg_book_but_yields_to_lrctag(self, alert_types):
        assert closeable_opposing_sources("HTFPVTSWP", alert_types) == frozenset(
            {"HTFPVTSWP", "FVGREV", "FVGCBO"}
        )

    def test_manual_or_unknown_returns_none_close_all(self, alert_types):
        assert closeable_opposing_sources("MANUAL", alert_types) is None
        assert closeable_opposing_sources(None, alert_types) is None

    def test_custom_row_is_honored_and_fvgcbo_mirrors_it(self):
        # Flip FVGREV's row so it may close LRCTAG — FVGCBO inherits the same.
        at = AlertTypesSettings.model_validate({"fvgrev": {"enabled": True, "closes_lrctag": True}})
        assert "LRCTAG" in closeable_opposing_sources("FVGREV", at)
        assert "LRCTAG" in closeable_opposing_sources("FVGCBO", at)
        assert "HTFPVTSWP" not in closeable_opposing_sources("FVGREV", at)

    def test_ematag_is_independent_book_by_default(self, alert_types):
        # Default: EMATAG closes only its own opposing trades, FVG family doesn't
        # touch EMATAG. The two coexist/mutual-block, neither evicts the other.
        assert closeable_opposing_sources("EMATAG", alert_types) == frozenset({"EMATAG"})
        assert "EMATAG" not in closeable_opposing_sources("FVGREV", alert_types)

    def test_ematag_closes_fvgrev_closes_whole_fvg_book(self):
        at = AlertTypesSettings.model_validate({"ematag": {"closes_fvgrev": True}})
        # Closing FVGREV closes the whole single-directional FVG book.
        assert closeable_opposing_sources("EMATAG", at) == frozenset({"EMATAG", "FVGREV", "FVGCBO"})

    def test_fvgrev_closes_ematag_handoff(self):
        # BT-validated handoff: FVGREV evicts opposing EMATAG (FVG > EMATAG).
        at = AlertTypesSettings.model_validate({"fvgrev": {"closes_ematag": True}})
        assert "EMATAG" in closeable_opposing_sources("FVGREV", at)
        assert "EMATAG" in closeable_opposing_sources("FVGCBO", at)  # mirrors FVGREV's row
        # EMATAG's own row is untouched — still an independent book.
        assert closeable_opposing_sources("EMATAG", at) == frozenset({"EMATAG"})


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

    def test_fvgrev_never_blocked_by_opposing_fvgcbo(self, alert_types):
        # Single FVG book: an opening FVGREV always closes an opposing FVGCBO.
        closeable = closeable_opposing_sources("FVGREV", alert_types)
        assert find_blocking_source(closeable, ["FVGCBO"]) is None

    def test_fvgcbo_never_blocked_by_opposing_fvgrev(self, alert_types):
        closeable = closeable_opposing_sources("FVGCBO", alert_types)
        assert find_blocking_source(closeable, ["FVGREV"]) is None

    def test_fvgcbo_blocked_by_opposing_lrctag(self, alert_types):
        closeable = closeable_opposing_sources("FVGCBO", alert_types)
        assert find_blocking_source(closeable, ["LRCTAG"]) == "LRCTAG"

    def test_close_all_never_blocks(self):
        assert find_blocking_source(None, ["LRCTAG", "HTFPVTSWP"]) is None

    def test_non_trade_opening_opposing_is_ignored(self, alert_types):
        # A manual/unknown opposing trade neither blocks nor is matrix-closed.
        closeable = closeable_opposing_sources("FVGREV", alert_types)
        assert find_blocking_source(closeable, ["MANUAL", None]) is None

    def test_first_blocker_wins(self, alert_types):
        closeable = closeable_opposing_sources("FVGREV", alert_types)
        assert find_blocking_source(closeable, ["FVGREV", "LRCTAG"]) == "LRCTAG"

    def test_ematag_and_fvgrev_mutual_block_by_default(self, alert_types):
        # Default no-flag matrix: each yields to the other's opposing position.
        ematag_closeable = closeable_opposing_sources("EMATAG", alert_types)
        assert find_blocking_source(ematag_closeable, ["FVGREV"]) == "FVGREV"
        fvgrev_closeable = closeable_opposing_sources("FVGREV", alert_types)
        assert find_blocking_source(fvgrev_closeable, ["EMATAG"]) == "EMATAG"

    def test_fvgrev_closes_ematag_handoff_blocking(self):
        # fvgrev.closes_ematag=True: FVGREV opens over opposing EMATAG (not blocked),
        # but EMATAG still yields to opposing FVGREV (its row is unchanged).
        at = AlertTypesSettings.model_validate({"fvgrev": {"closes_ematag": True}})
        assert find_blocking_source(closeable_opposing_sources("FVGREV", at), ["EMATAG"]) is None
        assert (
            find_blocking_source(closeable_opposing_sources("EMATAG", at), ["FVGREV"]) == "FVGREV"
        )

    def test_ematag_same_source_never_blocks(self, alert_types):
        closeable = closeable_opposing_sources("EMATAG", alert_types)
        assert find_blocking_source(closeable, ["EMATAG"]) is None


class TestExitReason:
    @pytest.mark.parametrize(
        "source,expected",
        [
            ("FVGREV", "fvgrev_direction_change"),
            ("FVGCBO", "fvgcbo_direction_change"),
            ("LRCTAG", "lrctag_direction_change"),
            ("HTFPVTSWP", "htfpvtswp_direction_change"),
            ("EMATAG", "ematag_direction_change"),
            ("MANUAL", "direction_change"),
            (None, "direction_change"),
        ],
    )
    def test_exit_reason_per_source(self, source, expected):
        assert dir_change_exit_reason(source) == expected
