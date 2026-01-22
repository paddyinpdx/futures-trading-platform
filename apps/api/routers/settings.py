"""
Settings Router

Manages application settings that can be toggled at runtime.
"""

from fastapi import APIRouter

from schemas.responses import RequireApprovalResponse
from schemas.settings import RequireApprovalUpdate
from utils.logger import log_info

router = APIRouter(prefix="/settings", tags=["Settings"])

# Module-level state
_require_approval_enabled: bool = False


def is_approval_required() -> bool:
    """Get the current require-approval setting. Used by trade processing."""
    return _require_approval_enabled


@router.get("/require-approval", response_model=RequireApprovalResponse, summary="Require Approval")
async def get_require_approval() -> RequireApprovalResponse:
    """Current state of the require approval setting."""
    return {"require_approval": _require_approval_enabled}


@router.patch("/require-approval", response_model=RequireApprovalResponse)
async def set_require_approval(body: RequireApprovalUpdate) -> RequireApprovalResponse:
    """Toggle the require approval setting."""
    global _require_approval_enabled
    _require_approval_enabled = body.enabled
    log_info(f"Require approval setting changed to: {_require_approval_enabled}")
    return {"require_approval": _require_approval_enabled}
