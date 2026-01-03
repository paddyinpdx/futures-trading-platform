"""
Request Validation Utilities

Common validation functions for API endpoints. Raises HTTPException on validation errors.
"""

from decimal import Decimal
from typing import Any, Optional
from uuid import UUID

from fastapi import HTTPException


def parse_uuid(value: str, field_name: str = "id") -> UUID:
    """Parse and validate a UUID string. Raises HTTPException if invalid."""
    try:
        return UUID(value)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid {field_name} format")


def parse_decimal(
    value: Any,
    field_name: str,
    required: bool = True,
    min_val: float = None,
    max_val: float = None
) -> Optional[Decimal]:
    """
    Parse a value as Decimal with optional range validation.
    Raises HTTPException on error.
    """
    if value is None:
        if required:
            raise HTTPException(status_code=400, detail=f"{field_name} is required")
        return None

    try:
        result = Decimal(str(value))
        if min_val is not None and float(result) < min_val:
            raise HTTPException(status_code=400, detail=f"{field_name} must be >= {min_val}")
        if max_val is not None and float(result) > max_val:
            raise HTTPException(status_code=400, detail=f"{field_name} must be <= {max_val}")
        return result
    except (ValueError, TypeError, ArithmeticError):
        raise HTTPException(status_code=400, detail=f"{field_name} must be a valid number")


def parse_float(
    value: Any,
    field_name: str,
    required: bool = True,
    min_val: float = None,
    max_val: float = None
) -> Optional[float]:
    """
    Parse a value as float with optional range validation.
    Raises HTTPException on error.
    """
    if value is None:
        if required:
            raise HTTPException(status_code=400, detail=f"{field_name} is required")
        return None

    try:
        result = float(value)
        if min_val is not None and result < min_val:
            raise HTTPException(status_code=400, detail=f"{field_name} must be >= {min_val}")
        if max_val is not None and result > max_val:
            raise HTTPException(status_code=400, detail=f"{field_name} must be <= {max_val}")
        return result
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail=f"{field_name} must be a number")


def parse_int(
    value: Any,
    field_name: str,
    required: bool = True,
    min_val: int = None,
    max_val: int = None
) -> Optional[int]:
    """
    Parse a value as int with optional range validation.
    Raises HTTPException on error.
    """
    if value is None:
        if required:
            raise HTTPException(status_code=400, detail=f"{field_name} is required")
        return None

    try:
        result = int(value)
        if min_val is not None and result < min_val:
            raise HTTPException(status_code=400, detail=f"{field_name} must be >= {min_val}")
        if max_val is not None and result > max_val:
            raise HTTPException(status_code=400, detail=f"{field_name} must be <= {max_val}")
        return result
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail=f"{field_name} must be an integer")


def safe_float(value) -> Optional[float]:
    """Safely convert a value to float, returning None if not possible."""
    if value is None:
        return None
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def safe_int(value) -> Optional[int]:
    """Safely convert a value to int, returning None if not possible."""
    if value is None:
        return None
    try:
        return int(value)
    except (ValueError, TypeError):
        return None
