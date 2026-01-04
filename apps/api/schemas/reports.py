"""
Pydantic models for reports endpoints.
"""

from typing import Optional

from pydantic import BaseModel


class EODTriggerRequest(BaseModel):
    """Request to trigger end-of-day processing."""

    price: Optional[float] = None
