# Pydantic models for API request/response validation

from schemas.alerts import TradeAlertRequest
from schemas.responses import (
    CloseAllResponse,
    ErrorResponse,
    PendingTradeResponse,
    StatusResponse,
    TradeClosedResponse,
    TradeModeResponse,
    TradeOpenedResponse,
    TradeUpdateResponse,
)
from schemas.trading import (
    ManualTradeRequest,
    PendingTradeUpdate,
    PriceProfitTargetUpdate,
    PriceStopLossUpdate,
    TradeModeUpdate,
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
    "TradeModeUpdate",
    # Webhook
    "WebhookPayload",
    "TTSAnnounceRequest",
    # Responses
    "StatusResponse",
    "ErrorResponse",
    "TradeUpdateResponse",
    "TradeOpenedResponse",
    "PendingTradeResponse",
    "TradeClosedResponse",
    "CloseAllResponse",
    "TradeModeResponse",
]
