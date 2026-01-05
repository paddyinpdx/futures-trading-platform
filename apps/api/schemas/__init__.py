# Pydantic models for API request/response validation

from schemas.reports import EODTriggerRequest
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
from schemas.simulation import ReplaySpeedUpdate, ReplayStartRequest
from schemas.trading import (
    ConfirmTradeRequest,
    ManualTradeRequest,
    OptionPriceStopUpdate,
    OptionPriceTargetUpdate,
    PendingTradeUpdate,
    ProfitTargetUpdate,
    SpxProfitTargetUpdate,
    SpxStopLossUpdate,
    StopLossUpdate,
    TradeModeUpdate,
)
from schemas.webhook import TTSAnnounceRequest, WebhookPayload

__all__ = [
    # Trading
    "StopLossUpdate",
    "ProfitTargetUpdate",
    "SpxProfitTargetUpdate",
    "SpxStopLossUpdate",
    "OptionPriceStopUpdate",
    "OptionPriceTargetUpdate",
    "PendingTradeUpdate",
    "ManualTradeRequest",
    "ConfirmTradeRequest",
    "TradeModeUpdate",
    # Webhook
    "WebhookPayload",
    "TTSAnnounceRequest",
    # Settings
    "RequireApprovalUpdate",
    # Reports
    "EODTriggerRequest",
    # Simulation
    "ReplayStartRequest",
    "ReplaySpeedUpdate",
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
