# Pydantic models for API request/response validation

from schemas.trading import (
    StopLossUpdate,
    ProfitTargetUpdate,
    SpxProfitTargetUpdate,
    SpxStopLossUpdate,
    OptionPriceStopUpdate,
    OptionPriceTargetUpdate,
    PendingTradeUpdate,
    ManualTradeRequest,
    ConfirmTradeRequest,
    TradeModeUpdate,
)
from schemas.webhook import WebhookPayload, TTSAnnounceRequest
from schemas.settings import RequireApprovalUpdate
from schemas.reports import EODTriggerRequest
from schemas.simulation import ReplayStartRequest, ReplaySpeedUpdate
from schemas.responses import (
    StatusResponse,
    ErrorResponse,
    TradeUpdateResponse,
    TradeOpenedResponse,
    PendingTradeResponse,
    TradeClosedResponse,
    CloseAllResponse,
    TradeModeResponse,
    ConfirmTradeResponse,
)
from schemas.alerts import ParsedTradeAlert, ParsedLevelAlert, ParsedPriceAlert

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
    # Alerts
    "ParsedTradeAlert",
    "ParsedLevelAlert",
    "ParsedPriceAlert",
]
