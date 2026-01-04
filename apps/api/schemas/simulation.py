"""
Pydantic models for simulation endpoints.
"""

from datetime import datetime

from pydantic import BaseModel, Field


class ReplayStartRequest(BaseModel):
    """Request to start a replay session."""

    start_time: datetime
    end_time: datetime
    speed: float = Field(default=1.0, ge=0.1, le=100.0)


class ReplaySpeedUpdate(BaseModel):
    """Request to update replay speed."""

    speed: float = Field(default=1.0, ge=0.1, le=100.0)
