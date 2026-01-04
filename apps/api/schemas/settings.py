"""
Pydantic models for settings endpoints.
"""

from pydantic import BaseModel


class RequireApprovalUpdate(BaseModel):
    """Update require approval setting."""

    enabled: bool = False
