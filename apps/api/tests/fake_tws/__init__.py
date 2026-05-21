"""Compatibility shim — FakeIB moved to apps/api/sim/ to be importable
from production-mode code (KERYX_FAKE_BROKER=1) without crossing the
tests/ boundary."""

from sim.fake_ib import FakeIB

__all__ = ["FakeIB"]
