# Pydantic models for API request/response validation

from schemas.alerts import TradeAlertRequest
from schemas.responses import (
    CloseAllResponse,
    ErrorResponse,
    PendingTradeResponse,
    StatusResponse,
    TradeClosedResponse,
    TradeUpdateResponse,
)
from schemas.trading import (
    ManualTradeRequest,
    PendingTradeUpdate,
    PriceProfitTargetUpdate,
    PriceStopLossUpdate,
)
from schemas.webhook import TTSAnnounceRequest, WebhookPayload

__all__ = [
    # Alerts
    "TradeAlertRequest",
    # Trading
    "PriceProfitTargetUpdate",
    "PriceStopLossUpdate",
    "PendingTradeUpdate",
    "ManualTradeRequest",
    # Webhook
    "WebhookPayload",
    "TTSAnnounceRequest",
    # Responses
    "StatusResponse",
    "ErrorResponse",
    "TradeUpdateResponse",
    "PendingTradeResponse",
    "TradeClosedResponse",
    "CloseAllResponse",
]
