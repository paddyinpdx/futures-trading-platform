"""SystemSettingsRepository JSONB decode/round-trip.

asyncpg returns JSONB as its raw text, so get() must json.loads it — the inverse
of set()'s json.dumps. The old hand-rolled decode forgot strings, so a stored
"22:00" came back as the quoted '"22:00"' and re-dumping it each save accreted
escaping layers (the compounding-backslash quiet-window bug).
"""

from unittest.mock import AsyncMock

import pytest

from repositories.system_settings import SystemSettingsRepository


def _repo_returning(jsonb_text: object) -> SystemSettingsRepository:
    repo = SystemSettingsRepository(db=None)
    repo.fetchrow = AsyncMock(return_value={"value": jsonb_text})  # type: ignore[method-assign]
    return repo


class TestDecode:
    @pytest.mark.asyncio
    async def test_string_is_unquoted(self):
        assert await _repo_returning('"22:00"').get("k") == "22:00"

    @pytest.mark.asyncio
    async def test_bool_int_float_null(self):
        assert await _repo_returning("true").get("k") is True
        assert await _repo_returning("false").get("k") is False
        assert await _repo_returning("42").get("k") == 42
        assert await _repo_returning("3.5").get("k") == 3.5
        assert await _repo_returning("null").get("k") is None

    @pytest.mark.asyncio
    async def test_list_and_dict(self):
        assert await _repo_returning("[1, 2, 3]").get("k") == [1, 2, 3]
        assert await _repo_returning('{"a": 1}').get("k") == {"a": 1}

    @pytest.mark.asyncio
    async def test_missing_returns_default(self) -> None:
        repo = SystemSettingsRepository(db=None)
        repo.fetchrow = AsyncMock(return_value=None)  # type: ignore[method-assign]
        assert await repo.get("k", default="fallback") == "fallback"


class TestRoundTrip:
    """set() then get() the captured JSONB text must return the original value —
    the property that was broken (and would re-corrupt on every save)."""

    @pytest.mark.parametrize("value", ["22:00", "05:30", True, 42, 3.5, None, ["a", "b"]])
    @pytest.mark.asyncio
    async def test_set_then_get_is_identity(self, value: object) -> None:
        repo = SystemSettingsRepository(db=None)
        captured: dict[str, object] = {}

        async def capture_execute(query: str, key: str, json_value: str) -> str:
            captured["stored"] = json_value
            return "OK"

        repo.execute = AsyncMock(side_effect=capture_execute)  # type: ignore[method-assign]
        await repo.set("k", value)

        repo.fetchrow = AsyncMock(return_value={"value": captured["stored"]})  # type: ignore[method-assign]
        assert await repo.get("k") == value
