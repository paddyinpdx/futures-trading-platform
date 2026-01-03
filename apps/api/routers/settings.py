"""
Settings Router

Manages application settings that can be toggled at runtime.
"""

from fastapi import APIRouter, Request

from utils.logger import log_info

router = APIRouter(prefix="/settings", tags=["Settings"])

# Module-level state
_require_approval_enabled: bool = False


def is_approval_required() -> bool:
    """Get the current require-approval setting. Used by trade processing."""
    return _require_approval_enabled


@router.get("/require-approval")
async def get_require_approval():
    """Get the current state of the require approval setting."""
    return {"require_approval": _require_approval_enabled}


@router.patch("/require-approval")
async def set_require_approval(request: Request):
    """Toggle the require approval setting."""
    global _require_approval_enabled
    data = await request.json()
    _require_approval_enabled = data.get("enabled", False)
    log_info(f"Require approval setting changed to: {_require_approval_enabled}")
    return {"require_approval": _require_approval_enabled}
