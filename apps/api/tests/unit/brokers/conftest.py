"""
Conftest for brokers tests.

Mocks the ib_async module before any broker modules are imported,
since ib_async is only installed in the Docker container.
"""

import sys
from unittest.mock import MagicMock

# Create mock ib_async module with the classes used by brokers/ibkr/client.py
_mock_ib_async = MagicMock()
_mock_ib_async.IB = MagicMock
_mock_ib_async.Ticker = MagicMock
_mock_ib_async.Contract = MagicMock
_mock_ib_async.ContFuture = MagicMock

sys.modules.setdefault("ib_async", _mock_ib_async)
