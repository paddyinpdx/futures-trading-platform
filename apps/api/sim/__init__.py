"""Local-sim infrastructure — FakeIB substitute for ib_async.IB.

Lives at apps/api/sim/ (not tests/) because it's used by BOTH the
integration test suite AND the local-dev fake-broker mode (started via
``KERYX_FAKE_BROKER=1``). Tests that need it import from here.
"""

from .fake_ib import FakeIB

__all__ = ["FakeIB"]
