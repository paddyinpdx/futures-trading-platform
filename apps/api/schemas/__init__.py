# Pydantic models for API request/response validation

from schemas.responses import (
    CloseAllResponse,
    ConfirmTradeResponse,
    ErrorResponse,
    PendingTradeResponse,
    StatusResponse,
    TradeClosedResponse,
    TradeModeResponse,
    TradeOpenedResponse,
    TradeUpdateResponse,
)
from schemas.settings import RequireApprovalUpdate
from schemas.trading import (
    ConfirmTradeRequest,
    ManualTradeRequest,
    PendingTradeUpdate,
    PriceProfitTargetUpdate,
    PriceStopLossUpdate,
    ProfitTargetUpdate,
    StopLossUpdate,
    TradeModeUpdate,
)
from schemas.webhook import TTSAnnounceRequest, WebhookPayload

__all__ = [
    # Trading
    "StopLossUpdate",
    "ProfitTargetUpdate",
    "PriceProfitTargetUpdate",
    "PriceStopLossUpdate",
    "PendingTradeUpdate",
    "ManualTradeRequest",
    "ConfirmTradeRequest",
    "TradeModeUpdate",
    # Webhook
    "WebhookPayload",
    "TTSAnnounceRequest",
    # Settings
    "RequireApprovalUpdate",
    # Responses
    "StatusResponse",
    "ErrorResponse",
    "TradeUpdateResponse",
    "TradeOpenedResponse",
    "PendingTradeResponse",
    "TradeClosedResponse",
    "CloseAllResponse",
    "TradeModeResponse",
    "ConfirmTradeResponse",
]
