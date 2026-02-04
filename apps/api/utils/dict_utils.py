"""Dictionary utility functions."""

from typing import cast

from domain.types import JsonValue


def deep_merge(base: dict[str, JsonValue], override: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """Deep merge two dicts, override takes precedence."""
    result = dict(base)  # Shallow copy
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            # Recursive merge for nested dicts
            # Cast needed: isinstance narrows to dict but not dict[str, JsonValue]
            result[key] = deep_merge(
                cast(dict[str, JsonValue], result[key]),
                value,
            )
        else:
            result[key] = value
    return result
