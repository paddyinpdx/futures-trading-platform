/**
 * WebSocket Event Contract
 *
 * This file defines all WebSocket events received from the backend.
 * Keep in sync with apps/api/events/types.py
 *
 * Event names ALWAYS match the backend class name exactly:
 *   - Backend class: PriceUpdatedEvent
 *   - Frontend type: "PriceUpdatedEvent"
 *   - Handler name: PriceUpdatedEvent
 */

// =============================================================================
// WebSocket Message Types
// =============================================================================

export type WebSocketEventType =
  // Price Events
  | 'PriceUpdatedEvent'
  // Position Events
  | 'PositionsSnapshotEvent'
  // Trade Lifecycle Events
  | 'TradePendingEvent'
  | 'TradeTriggeredEvent'
  | 'TradeOpenedEvent'
  | 'TradeClosedEvent'
  | 'TradeScaleOutEvent'
  | 'TradeSettingsChangedEvent'
  // Alert Events
  | 'TradeAlertQualifiedEvent'
  | 'TradeAlertDisqualifiedEvent'
  // Market Events
  | 'MarketConditionsChangedEvent'
  | 'GapDetectedEvent'
  | 'GapFilledEvent'
  | 'ZoneFilledEvent'
  // Config Events
  | 'ProfileConfigChangedEvent'
  // Error Events
  | 'ErrorRaisedEvent'
  // Confirmation Events
  | 'TradeConfirmationRequiredEvent'
  // Auth Events
  | 'SchwabAuthStatus'

export interface WebSocketMessage<T = unknown> {
  type: WebSocketEventType
  data: T
}

// =============================================================================
// PriceUpdatedEvent
// =============================================================================

export interface PriceUpdatedEventData {
  ticker: string
  price: number
  timestamp: string
}

// =============================================================================
// PositionsSnapshotEvent
// =============================================================================

export interface PositionsSnapshotEventData {
  open_positions: OpenPosition[]
  closed_positions: ClosedPosition[]
  pending_orders: PendingOrder[]
  summary: PositionsSummary
  current_price?: number
  ticker_prices?: Record<string, number>
}

export interface OpenPosition {
  id: string
  opened_at: string
  ticker: string
  trading_account: string
  direction: 'bullish' | 'bearish' | 'long' | 'short'
  entry_price: number
  current_price: number
  pnl_pct: number
  pnl_dollars: number
  peak_pnl_pct: number
  peak_pnl_dollars: number
  max_drawdown_pct: number
  max_drawdown_dollars: number
  profit_target: number | null
  stop_loss: number | null
  breakeven_triggered: boolean
  management_mode: string | null
  is_live: boolean
  tags: string
  manual: boolean
  raw_confidence: number | null
  qualified_confidence: number | null
  qualification_details: Record<string, unknown> | null
  price_source: string
  target_mode: string
  price_profit_target: number | null
  price_stop_loss: number | null
  breakeven_mode: string
  price_breakeven: number | null
  instrument_type: string
  contract_multiplier: number
  quantity: number
}

export interface ClosedPosition {
  id: string
  opened_at: string
  closed_at: string | null
  ticker: string
  trading_account: string
  direction: 'bullish' | 'bearish' | 'long' | 'short'
  instrument_type: string
  entry_price: number
  exit_price: number
  pnl_pct: number
  pnl_dollars: number
  peak_pnl_pct: number
  max_drawdown_pct: number
  exit_reason: string | null
  tags: string
  manual: boolean
  raw_confidence: number | null
  qualified_confidence: number | null
  qualification_details: Record<string, unknown> | null
}

export interface PendingOrder {
  id: string
  opened_at: string
  ticker: string
  direction: 'bullish' | 'bearish' | 'long' | 'short'
  status: 'pending' | 'closed'
  limit_price: number
  entry_price_mode: string
  trading_account: string
  target_mode: string | null
  price_profit_target: number | null
  price_stop_loss: number | null
  breakeven_mode: string | null
  price_breakeven: number | null
  raw_score: number | null
  qualified_score: number | null
  is_live: boolean
  approval_required: boolean
  /** Why pending order was cancelled (null if still active) */
  exit_reason: 'cancelled' | 'eod_pending' | 'invalidated' | null
}

export interface PositionsSummary {
  open_count: number
  closed_count: number
  pending_count: number
  breakeven_count: number
  total_pnl_dollars: number
}

// =============================================================================
// Trade Lifecycle Events
// =============================================================================

export interface TradeEventData {
  id: string
  ticker: string
  direction: 'bullish' | 'bearish' | 'long' | 'short'
  entry_price: number
  status: 'pending' | 'open' | 'closed'
  [key: string]: unknown
}

export interface TradePendingEventData extends TradeEventData {
  limit_price: number
}

export interface TradeTriggeredEventData extends TradeEventData {
  trigger_price?: number
}

// eslint-disable-next-line @typescript-eslint/no-empty-object-type
export interface TradeOpenedEventData extends TradeEventData {}

export interface TradeClosedEventData extends TradeEventData {
  exit_price: number
  exit_reason: string
  pnl_pct: number
  pnl_dollars: number
}

export interface TradeScaleOutEventData {
  trade_id: string
  ticker: string
  direction: string
  quantity: number
  remaining_quantity: number
  exit_price: number
  exit_reason: string
  pnl_points: number
  pnl_dollars: number
  timestamp: string
}

export interface TradeSettingsChangedEventData extends TradeEventData {
  changed_fields?: string[]
}

// =============================================================================
// Alert Events
// =============================================================================

export interface TradeAlertQualifiedEventData {
  alert_id: string
  ticker: string
  source: string
  message: string
  direction: 'bullish' | 'bearish' | null
  raw_confidence: number
  qualified_confidence: number
  price: number | null
  icons: string
  timestamp: string
  qualification_details: Record<string, unknown> | null
  qualification_tags: string[] | null
  trade_opened: boolean
  trade_id: string | null
}

export interface TradeAlertDisqualifiedEventData {
  alert_id: string
  ticker: string
  source: string
  message: string
  direction: 'bullish' | 'bearish' | null
  raw_confidence: number
  qualified_confidence: number
  price: number | null
  icons: string
  timestamp: string
  disqualification_reason: string
  qualification_details: Record<string, unknown> | null
}

// =============================================================================
// Market Events
// =============================================================================

export type MomentumState = 'BullAccel' | 'BullDecel' | 'BearAccel' | 'BearDecel'

export interface MarketConditionsChangedEventData {
  ticker?: string
  opinion_score: number
  momentum_state?: MomentumState
  volatility_percentile?: number
  timestamp: string
  [key: string]: unknown
}

export type GapType = 'gap_up' | 'gap_down'

export interface GapDetectedEventData {
  ticker: string
  gap_type: GapType
  gap_size: number
  open_price: number
  previous_close: number
  timestamp: string
}

export interface GapFilledEventData {
  ticker: string
  gap_type: GapType
  gap_size: number
  fill_price: number
  timestamp: string
}

export interface ZoneFilledEventData {
  ticker: string
  zone_id: string
  zone_type: string
  top_price: number
  bottom_price: number
  fill_price: number
  timestamp: string
}

// =============================================================================
// Config Events
// =============================================================================

export interface ProfileConfigChangedEventData {
  profile_name: string
  reason: string
  timestamp: string
  changed_fields?: string[]
}

// =============================================================================
// Error Events
// =============================================================================

export type ErrorSeverity = 'critical' | 'error' | 'warning'

export interface ErrorRaisedEventData {
  message: string
  timestamp: string
  context?: string
  severity?: ErrorSeverity
  error_code?: string
  details?: Record<string, unknown>
  traceback?: string
}

// =============================================================================
// Confirmation Events
// =============================================================================

export interface TradeConfirmationRequiredEventData {
  alert_id: string
  alert: Record<string, unknown>
  qualified_confidence: number
  qualification_tags: string[]
  reason: string
  timestamp: string
}

// =============================================================================
// Auth Events
// =============================================================================

export interface SchwabAuthStatusData {
  authenticated: boolean
  message: string
  timestamp: string
}

// =============================================================================
// Audio Message (Binary)
// =============================================================================

export interface AudioMessageHeader {
  text: string
}

export interface AudioMessage {
  text: string
  audio: ArrayBuffer
}

// =============================================================================
// Message Handlers Interface
// =============================================================================

export interface WebSocketMessageHandlers {
  // Price Events
  PriceUpdatedEvent?: (data: PriceUpdatedEventData) => void
  // Position Events
  PositionsSnapshotEvent?: (data: PositionsSnapshotEventData) => void
  // Trade Lifecycle Events
  TradePendingEvent?: (data: TradePendingEventData) => void
  TradeTriggeredEvent?: (data: TradeTriggeredEventData) => void
  TradeOpenedEvent?: (data: TradeOpenedEventData) => void
  TradeClosedEvent?: (data: TradeClosedEventData) => void
  TradeScaleOutEvent?: (data: TradeScaleOutEventData) => void
  TradeSettingsChangedEvent?: (data: TradeSettingsChangedEventData) => void
  // Alert Events
  TradeAlertQualifiedEvent?: (data: TradeAlertQualifiedEventData) => void
  TradeAlertDisqualifiedEvent?: (data: TradeAlertDisqualifiedEventData) => void
  // Market Events
  MarketConditionsChangedEvent?: (data: MarketConditionsChangedEventData) => void
  GapDetectedEvent?: (data: GapDetectedEventData) => void
  GapFilledEvent?: (data: GapFilledEventData) => void
  ZoneFilledEvent?: (data: ZoneFilledEventData) => void
  // Config Events
  ProfileConfigChangedEvent?: (data: ProfileConfigChangedEventData) => void
  // Error Events
  ErrorRaisedEvent?: (data: ErrorRaisedEventData) => void
  // Confirmation Events
  TradeConfirmationRequiredEvent?: (data: TradeConfirmationRequiredEventData) => void
  // Auth Events
  SchwabAuthStatus?: (data: SchwabAuthStatusData) => void
  // Audio/Connection
  onAudio?: (message: AudioMessage) => void
  onConnect?: () => void
  onDisconnect?: () => void
  onError?: (error: Event) => void
}
