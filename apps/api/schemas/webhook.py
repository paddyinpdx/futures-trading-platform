"""
Pydantic models for webhook endpoints.
"""

from typing import Optional

from pydantic import BaseModel


class WebhookPayload(BaseModel):
    """TradingView webhook payload."""

    message: str


class WebhookResponse(BaseModel):
    """Response from webhook endpoint."""

    status: str
    message: Optional[str] = None
    alert_id: Optional[str] = None


class TTSAnnounceRequest(BaseModel):
    """Request for TTS announcement."""

    message: str
    voice: Optional[str] = None
    icon: Optional[str] = None
