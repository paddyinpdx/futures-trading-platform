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

import type { StopInfo, TradeAlertInfo } from './position'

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
  | 'TradePartialCloseEvent'
  | 'TradeSettingsChangedEvent'
  // Alert Events
  | 'TradeAlertQualifiedEvent'
  | 'TradeAlertDisqualifiedEvent'
  | 'NativeAlertStoredEvent'
  // Market Events
  | 'GapDetectedEvent'
  | 'GapFilledEvent'
  | 'ZoneFilledEvent'
  // Config Events
  | 'ProfileConfigChangedEvent'
  // Error Events
  | 'TradeErrorEvent'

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
  ticker_prices?: Record<
    string,
    { current: number | null; reference: number | null; reference_type: string }
  >
}

export interface OpenPosition {
  id: string
  opened_at: string
  ticker: string
  trading_account: string
  direction: 'long' | 'short'
  entry_price: number
  current_price: number
  pnl_pct: number
  pnl_dollars: number
  peak_pnl_pts: number
  peak_pnl_dollars: number
  max_drawdown_pts: number
  max_drawdown_dollars: number
  tags: string
  manual: boolean
  qualification_details: Record<string, unknown> | null
  price_source: string
  price_profit_target: number | null
  trade_alert: TradeAlertInfo | null
  stop: StopInfo | null
  instrument_type: string
  contract_multiplier: number
  quantity: number
  trade_mode: 'live' | 'paper' | 'sim'
}

export interface ClosedPosition {
  id: string
  opened_at: string
  closed_at: string | null
  ticker: string
  trading_account: string
  direction: 'long' | 'short'
  instrument_type: string
  entry_price: number
  exit_price: number
  pnl_pct: number
  pnl_dollars: number
  peak_pnl_pts: number
  max_drawdown_pts: number
  exit_reason: string | null
  tags: string
  manual: boolean
  qualification_details: Record<string, unknown> | null
}

export interface PendingOrder {
  id: string
  opened_at: string
  ticker: string
  direction: 'long' | 'short'
  status: 'pending' | 'closed'
  limit_price: number
  trading_account: string
  price_profit_target?: number | null
  stop?: StopInfo | null
  /** Why pending order was cancelled (null if still active). Post-migration
   * 145 the status enum collapsed so 'invalidated' and 'expired' fold into
   * 'cancelled'; the distinction now lives in `reason` rather than status.
   */
  exit_reason?: 'cancelled' | 'eod_pending' | null
}

export interface PositionsSummary {
  open_count: number
  closed_count: number
  pending_count: number
  total_pnl_dollars: number
  total_points?: number
  exit_breakdown?: Record<string, number>
}

// =============================================================================
// Trade Lifecycle Events
// =============================================================================

export interface TradeEventData {
  id: string
  ticker: string
  direction: 'long' | 'short'
  entry_price: number
  status: 'pending' | 'open' | 'closing' | 'closed'
  [key: string]: unknown
}

export interface TradePendingEventData extends TradeEventData {
  limit_price: number
}

export interface TradeTriggeredEventData extends TradeEventData {
  trigger_price?: number
}

export interface AlertMetadata {
  alert_id: string
  ticker: string
  source: string
  message: string
  direction: 'bullish' | 'bearish' | null
  price: number | null
  icons: string
  qualification_details: Record<string, unknown> | null
}

export interface TradeOpenedEventData extends TradeEventData {
  /** Alert data piggybacked onto trade opened event for alerts store. */
  alert_metadata?: AlertMetadata
}

export interface TradeClosedEventData extends TradeEventData {
  exit_price: number
  exit_reason: string
  pnl_pct: number
  pnl_dollars: number
}

export interface TradePartialCloseEventData {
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
  price: number | null
  icons: string
  timestamp: string
  disqualification_reason: string
  qualification_details: Record<string, unknown> | null
}

/** Native advisory alert (CONF, scenarios) pushed to the Native Alerts feed. */
export interface NativeAlertStoredEventData {
  id: string
  ticker: string
  source: string
  message: string
  direction: 'bullish' | 'bearish' | null
  price: number
  icons: string
  timestamp: string
}

// =============================================================================
// Market Events
// =============================================================================

export type GapDirection = 'up' | 'down'

export interface GapDetectedEventData {
  ticker: string
  distance: number
  direction: GapDirection
  fill_price: number
  created_at: string
}

export interface GapFilledEventData {
  ticker: string
  distance: number
  direction: GapDirection
  fill_price: number
  /** Identifies which gap filled — a ticker can hold several open at once. */
  created_at: string
  filled_at: string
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

export interface TradeErrorEventData {
  source: string
  error: string
  alert_id: string | null
  timestamp: string
}

// =============================================================================
// Audio Message (Binary)
// =============================================================================

export interface AudioMessageHeader {
  text: string
  ts?: number
}

export interface AudioMessage {
  text: string
  audio: ArrayBuffer
  sentAt?: number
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
  TradePartialCloseEvent?: (data: TradePartialCloseEventData) => void
  TradeSettingsChangedEvent?: (data: TradeSettingsChangedEventData) => void
  // Alert Events
  TradeAlertQualifiedEvent?: (data: TradeAlertQualifiedEventData) => void
  TradeAlertDisqualifiedEvent?: (data: TradeAlertDisqualifiedEventData) => void
  NativeAlertStoredEvent?: (data: NativeAlertStoredEventData) => void
  // Market Events
  GapDetectedEvent?: (data: GapDetectedEventData) => void
  GapFilledEvent?: (data: GapFilledEventData) => void
  ZoneFilledEvent?: (data: ZoneFilledEventData) => void
  // Config Events
  ProfileConfigChangedEvent?: (data: ProfileConfigChangedEventData) => void
  // Error Events
  TradeErrorEvent?: (data: TradeErrorEventData) => void
  // Audio/Connection
  onAudio?: (message: AudioMessage) => void
  onConnect?: () => void
  onDisconnect?: () => void
  onError?: (error: Event) => void
}
