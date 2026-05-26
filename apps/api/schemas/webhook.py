"""
Pydantic models for webhook endpoints.
"""

from typing import Literal, Optional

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
    """Request for ad-hoc push notification via Pushover.

    ``channel`` selects which Pushover application the message is routed
    through — see ``services/pushover_service.py``. Defaults to ``trades``
    since most ad-hoc operator pings are about open positions or IBKR ops.
    """

    title: str = Field(..., max_length=250)
    message: str = Field(..., max_length=1024)
    channel: Literal["alerts", "trades"] = "trades"
    priority: int = Field(default=0, ge=-2, le=2)
    retry: int = Field(default=60, ge=30)
    expire: int = Field(default=600, ge=60, le=10800)
    sound: Optional[str] = None


class ReconciliationAckRequest(BaseModel):
    """Silence a reconciliation issue signature for N minutes."""

    signature: str = Field(..., min_length=1, max_length=200)
    minutes: int = Field(default=30, ge=1, le=1440)
