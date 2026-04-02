"""
Pydantic models for webhook endpoints.
"""

from typing import Optional

from pydantic import BaseModel, Field

# Maximum allowed message length for webhooks
MAX_WEBHOOK_MESSAGE_LENGTH = 200


class WebhookPayload(BaseModel):
    """TradingView webhook payload."""

    message: str = Field(..., max_length=MAX_WEBHOOK_MESSAGE_LENGTH)
    timestamp: Optional[str] = Field(None, description="Optional timestamp for historical alerts")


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


class PushNotificationRequest(BaseModel):
    """Request for ad-hoc push notification via Pushover."""

    title: str = Field(..., max_length=250)
    message: str = Field(..., max_length=1024)
