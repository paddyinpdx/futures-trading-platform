"""
Settings Router

Manages application settings that can be toggled at runtime.
Settings persist to the database (system_settings table).
"""

from fastapi import APIRouter, Depends

from schemas.responses import RequireApprovalResponse
from schemas.settings import RequireApprovalUpdate
from utils.dependencies import get_repositories
from utils.logger import log_info

router = APIRouter(prefix="/settings", tags=["Settings"])


async def is_approval_required(repos=None) -> bool:
    """
    Get the current require-approval setting. Used by trade processing.

    Args:
        repos: Optional Repositories instance. If None, returns False (safe default).
              Pass repos from dependency injection when available.
    """
    if repos is None:
        return False
    return await repos.system_settings.get_bool("require_approval_always", default=False)


@router.get("/require-approval", response_model=RequireApprovalResponse, summary="Require Approval")
async def get_require_approval(repos=Depends(get_repositories)) -> RequireApprovalResponse:
    """Current state of the require approval setting."""
    enabled = await repos.system_settings.get_bool("require_approval_always", default=False)
    return {"require_approval": enabled}


@router.patch("/require-approval", response_model=RequireApprovalResponse)
async def set_require_approval(
    body: RequireApprovalUpdate,
    repos=Depends(get_repositories),
) -> RequireApprovalResponse:
    """Toggle the require approval setting. Persists to database."""
    await repos.system_settings.set("require_approval_always", body.enabled)
    log_info(f"Require approval setting changed to: {body.enabled}")
    return {"require_approval": body.enabled}
