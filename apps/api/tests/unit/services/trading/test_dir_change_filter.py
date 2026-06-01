"""Unit tests for `resolve_close_opposing_source_filter`.

Pure-function resolver that decides which opposing-direction trades a
new alert should close. Extracted from `TradeService._create_trade` for
testability so the HTFMR branch (the newest family) has explicit
coverage and the FVGREV / fallback branches don't regress.

Truth table guarded by these tests:

  alert.source | metadata.htfmr | → source_filter           | reason
  ─────────────|────────────────|───────────────────────────|──────────────────────────
  LRCTAG       | present        | {LRCTAG, HTFPVTSWP}       | htfmr_direction_change
  HTFPVTSWP    | present        | {LRCTAG, HTFPVTSWP}       | htfmr_direction_change
  FVGREV       | absent         | {FVGREV}                  | fvgrev_direction_change
  FVGREV       | present (rare) | {LRCTAG, HTFPVTSWP}       | htfmr_direction_change ← htfmr wins
  PWR / other  | absent         | None (close-all)          | direction_change
  manual       | absent         | None (close-all)          | direction_change
"""

from __future__ import annotations

import pytest

from services.trading._dir_change_filter import resolve_close_opposing_source_filter


class TestHTFMRPathwayWinsByMetadata:
    """`metadata.htfmr` presence is the unambiguous HTFMR signal — overrides
    any `alert.source` based heuristic."""

    def test_lrctag_with_htfmr_metadata_yields_pair_filter(self) -> None:
        """An LRCTAG-sourced trade opening via the HTFMR mechanism must
        close opposing trades from both HTFMR origins (LRCTAG and
        HTFPVTSWP), not just its own source."""
        filt, reason = resolve_close_opposing_source_filter(
            {
                "source": "LRCTAG",
                "metadata": {
                    "htfmr": {"origin_source": "LRCTAG", "tp1_pts": 120.0, "tp2_pts": 240.0}
                },
            }
        )
        assert filt == frozenset({"LRCTAG", "HTFPVTSWP"})
        assert reason == "htfmr_direction_change"

    def test_htfpvtswp_with_htfmr_metadata_yields_pair_filter(self) -> None:
        """Symmetric to LRCTAG — both origins close each other's prior
        opposing trades. The HTFMR plan treats them as one category."""
        filt, reason = resolve_close_opposing_source_filter(
            {
                "source": "HTFPVTSWP",
                "metadata": {
                    "htfmr": {"origin_source": "HTFPVTSWP", "tp1_pts": 150.0, "tp2_pts": 300.0}
                },
            }
        )
        assert filt == frozenset({"LRCTAG", "HTFPVTSWP"})
        assert reason == "htfmr_direction_change"

    def test_metadata_htfmr_with_falsy_payload_still_signals_htfmr(self) -> None:
        """The signal is `metadata.htfmr is not None` — even an empty
        dict counts. This matches the trigger monitor's actual behavior
        (it always populates the dict with origin_source / sl_initial_pts
        / etc., but if a future code path ever sets it to an empty dict
        as a flag, the closure scope should still be HTFMR)."""
        filt, reason = resolve_close_opposing_source_filter(
            {"source": "LRCTAG", "metadata": {"htfmr": {}}}
        )
        assert filt == frozenset({"LRCTAG", "HTFPVTSWP"})
        assert reason == "htfmr_direction_change"

    def test_htfmr_metadata_takes_precedence_over_source(self) -> None:
        """If `source` happens to be FVGREV but `metadata.htfmr` is set,
        the HTFMR branch wins. This shouldn't happen in production (the
        trigger monitor never publishes with source=FVGREV) but the
        resolver should be source-agnostic — `metadata.htfmr` is the
        load-bearing signal, not the source name."""
        filt, reason = resolve_close_opposing_source_filter(
            {"source": "FVGREV", "metadata": {"htfmr": {"origin_source": "LRCTAG"}}}
        )
        assert filt == frozenset({"LRCTAG", "HTFPVTSWP"})
        assert reason == "htfmr_direction_change"


class TestFVGREVBranch:
    """FVGREV closes only opposing FVGREV trades — the original
    same-family policy that predates HTFMR."""

    def test_fvgrev_without_htfmr_metadata(self) -> None:
        filt, reason = resolve_close_opposing_source_filter({"source": "FVGREV", "metadata": None})
        assert filt == frozenset({"FVGREV"})
        assert reason == "fvgrev_direction_change"

    def test_fvgrev_with_unrelated_metadata(self) -> None:
        """Non-htfmr keys in metadata (e.g., FVGREV's zone info) must
        NOT be confused with the HTFMR signal."""
        filt, reason = resolve_close_opposing_source_filter(
            {
                "source": "FVGREV",
                "metadata": {
                    "zone_id": "abc123",
                    "confirm_time": "10:30",
                    # Critically: NO "htfmr" key.
                },
            }
        )
        assert filt == frozenset({"FVGREV"})
        assert reason == "fvgrev_direction_change"

    def test_fvgrev_with_metadata_htfmr_none(self) -> None:
        """`metadata.htfmr is None` (the key is present but explicitly
        None) must NOT trigger the HTFMR branch — the resolver checks
        `is not None`."""
        filt, reason = resolve_close_opposing_source_filter(
            {"source": "FVGREV", "metadata": {"htfmr": None}}
        )
        assert filt == frozenset({"FVGREV"})
        assert reason == "fvgrev_direction_change"


class TestFallbackBranch:
    """Sources outside the known families fall through to None (close-all).
    This covers manual trades and any future source we haven't added a
    family branch for."""

    def test_unknown_source_yields_none_filter(self) -> None:
        filt, reason = resolve_close_opposing_source_filter({"source": "MANUAL", "metadata": None})
        assert filt is None
        assert reason == "direction_change"

    def test_missing_source_yields_none_filter(self) -> None:
        """Manual trades may omit `source` entirely. The resolver should
        treat that the same as 'unknown'."""
        filt, reason = resolve_close_opposing_source_filter({"metadata": None})
        assert filt is None
        assert reason == "direction_change"

    def test_empty_alert_yields_none_filter(self) -> None:
        """Defensive: completely empty dict (shouldn't happen but
        wouldn't break anything if it did)."""
        filt, reason = resolve_close_opposing_source_filter({})
        assert filt is None
        assert reason == "direction_change"

    def test_pwr_source_yields_none(self) -> None:
        """PWR alerts are TTS-only and don't actually reach this code
        path in production, but the resolver should still classify them
        in the fallback bucket if ever called."""
        filt, reason = resolve_close_opposing_source_filter({"source": "PWR", "metadata": None})
        assert filt is None
        assert reason == "direction_change"


class TestMetadataShapeRobustness:
    """The resolver inspects `alert.get('metadata')` and treats non-dict
    metadata as 'no htfmr signal'. Production paths always pass dict or
    None, but the resolver is defensive against malformed data because
    the production path branches on metadata shape elsewhere too."""

    def test_metadata_is_not_a_dict_falls_through(self) -> None:
        """If metadata is somehow a string / list / other type, the
        resolver must not try to call .get on it. Behavior: ignore the
        metadata and treat as fallback (or FVGREV branch if source matches)."""
        # source=FVGREV → falls through to FVGREV branch.
        filt, reason = resolve_close_opposing_source_filter(
            {"source": "FVGREV", "metadata": "not_a_dict"}
        )
        assert filt == frozenset({"FVGREV"})
        assert reason == "fvgrev_direction_change"

        # source=PWR with non-dict metadata → fallback.
        filt, reason = resolve_close_opposing_source_filter(
            {"source": "PWR", "metadata": ["also_not_a_dict"]}
        )
        assert filt is None
        assert reason == "direction_change"


class TestImmutability:
    """The resolver must not mutate its input. The returned frozenset is
    immutable by definition, but verify the alert dict isn't touched.
    """

    def test_alert_not_mutated(self) -> None:
        original: dict[str, object] = {
            "source": "LRCTAG",
            "metadata": {"htfmr": {"origin_source": "LRCTAG"}, "other": 1},
        }
        metadata = original["metadata"]
        assert isinstance(metadata, dict)
        snapshot = {
            "source": original["source"],
            "metadata": dict(metadata),
        }
        resolve_close_opposing_source_filter(original)
        assert original == snapshot

    def test_frozenset_returned_for_filter(self) -> None:
        """Downstream code may use `in` against the filter — frozenset
        guarantees O(1) membership without risk of accidental mutation."""
        filt, _ = resolve_close_opposing_source_filter(
            {"source": "LRCTAG", "metadata": {"htfmr": {}}}
        )
        assert isinstance(filt, frozenset)
        # Cross-check actual membership semantics that callers rely on.
        assert "LRCTAG" in filt
        assert "HTFPVTSWP" in filt
        assert "FVGREV" not in filt


class TestReasonStability:
    """`reason` is written to `trade_exits.exit_reason` and read by trade
    analysis / dashboards. Hard-pin the exact strings so a typo PR can't
    break downstream filtering or analytics queries."""

    @pytest.mark.parametrize(
        "alert, expected_reason",
        [
            (
                {"source": "LRCTAG", "metadata": {"htfmr": {}}},
                "htfmr_direction_change",
            ),
            (
                {"source": "HTFPVTSWP", "metadata": {"htfmr": {}}},
                "htfmr_direction_change",
            ),
            ({"source": "FVGREV", "metadata": None}, "fvgrev_direction_change"),
            ({"source": "MANUAL", "metadata": None}, "direction_change"),
        ],
    )
    def test_reason_strings(self, alert: dict, expected_reason: str) -> None:
        _, reason = resolve_close_opposing_source_filter(alert)
        assert reason == expected_reason


class TestCrossFamilyClose:
    """`cross_family_close=True` (the profile default) widens trade-opening
    alerts to close opposing trades across ALL trade-opening families
    (FVGREV + both HTFMR origins), so a long HTFPVTSWP is closed by an
    opposing FVGREV and vice versa. The fallback (manual/unknown) stays
    close-all. Reason labels are unchanged — they attribute to the closer.
    """

    UNIFIED = frozenset({"FVGREV", "LRCTAG", "HTFPVTSWP"})

    def test_fvgrev_closes_all_trade_opening_families(self) -> None:
        filt, reason = resolve_close_opposing_source_filter(
            {"source": "FVGREV", "metadata": None}, cross_family_close=True
        )
        assert filt == self.UNIFIED
        assert reason == "fvgrev_direction_change"

    def test_htfmr_lrctag_closes_all_trade_opening_families(self) -> None:
        filt, reason = resolve_close_opposing_source_filter(
            {"source": "LRCTAG", "metadata": {"htfmr": {"origin_source": "LRCTAG"}}},
            cross_family_close=True,
        )
        assert filt == self.UNIFIED
        assert reason == "htfmr_direction_change"

    def test_htfmr_htfpvtswp_closes_all_trade_opening_families(self) -> None:
        filt, reason = resolve_close_opposing_source_filter(
            {"source": "HTFPVTSWP", "metadata": {"htfmr": {"origin_source": "HTFPVTSWP"}}},
            cross_family_close=True,
        )
        assert filt == self.UNIFIED
        assert reason == "htfmr_direction_change"

    def test_fallback_stays_close_all_when_cross_family_on(self) -> None:
        """Manual / unknown sources already close all opposing trades —
        the toggle doesn't change that (None means close-all)."""
        filt, reason = resolve_close_opposing_source_filter(
            {"source": "MANUAL", "metadata": None}, cross_family_close=True
        )
        assert filt is None
        assert reason == "direction_change"

    def test_unified_set_is_exactly_the_trade_opening_sources(self) -> None:
        """Guard the unified set against accidental drift — it must be
        exactly FVGREV + the HTFMR origins, nothing more."""
        from services.trading._dir_change_filter import UNIFIED_TRADE_SOURCES

        assert UNIFIED_TRADE_SOURCES == self.UNIFIED

    def test_default_is_same_family(self) -> None:
        """The pure function defaults to same-family (False) so direct
        callers opt into cross-family explicitly; the profile field is
        what defaults to on in production."""
        filt, _ = resolve_close_opposing_source_filter({"source": "FVGREV", "metadata": None})
        assert filt == frozenset({"FVGREV"})
