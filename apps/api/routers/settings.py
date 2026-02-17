"""
Settings Router

Manages application settings that can be toggled at runtime.
Settings persist to the database (system_settings table).
"""

from fastapi import APIRouter

router = APIRouter(prefix="/settings", tags=["Settings"])
