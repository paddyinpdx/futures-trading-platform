import { api } from '@/api/client'
import { audioService } from '@/services/audio'
import { configService, log } from '@/services/config'
import { schedulerService } from '@/services/scheduler'
import { wsService } from '@/services/websocket'
import { useAlertsStore } from '@/stores/useAlertsStore'
import { useErrorStore } from '@/stores/useErrorStore'
import { usePendingTradeStore } from '@/stores/usePendingTradeStore'
import { usePositionsStore } from '@/stores/usePositionsStore'
import { useSystemStore } from '@/stores/useSystemStore'
import { useEffect } from 'react'
import { toast } from 'sonner'

export function useWebSocket() {
  const { updatePosition, fetchAll } = usePositionsStore()
  const { addAlert } = useAlertsStore()
  const { setConnected, updatePrice } = useSystemStore()
  const { addError } = useErrorStore()
  const { setPendingTrade } = usePendingTradeStore()

  useEffect(() => {
    // Try to enable audio (may be suspended until user interaction)
    audioService.enable().catch((error) => {
      console.error('Failed to enable audio:', error)
    })

    // Fetch current SPX gap on startup
    api.getCurrentGap('SPX')
      .then((gap) => {
        if (gap) {
          useSystemStore.getState().setGaps([gap])
        }
      })
      .catch((error) => {
        console.error('Failed to fetch current gap:', error)
      })

    // Load config first, then start scheduler
    configService
      .load()
      .then(() => {
        schedulerService.start()
      })
      .catch((error) => {
        console.error('Failed to load config:', error)
      })

    const wsUrl = import.meta.env.DEV
      ? 'ws://localhost:8001'
      : `ws://${window.location.host}`

    log(`Connecting to WebSocket at ${wsUrl}...`)

    wsService.connect(wsUrl, {
      onConnect: () => {
        log('Connection successful. Waiting for alerts...')
        setConnected(true)
        // Fetch initial data
        fetchAll()
      },

      onDisconnect: () => {
        log('WebSocket disconnected')
        setConnected(false)
      },

      onError: (error) => {
        console.error('[WS] Error:', error)
      },

      onAudio: async (message) => {
        log(`--- Alert Received: ${message.text} ---`)
        await audioService.play(message.audio, message.text)
      },

      // Price Events
      PriceUpdatedEvent: (data) => {
        updatePrice(data.ticker, data.price)
      },

      // Position Events - MERGE updates into existing state
      // Per CLAUDE-decisions.md: REST authoritative, WebSocket incremental
      PositionsSnapshotEvent: (data) => {
        const positionsStore = usePositionsStore.getState()

        // Check if this is a lightweight P&L update (has open_positions but no closed_positions)
        // or a full snapshot (has closed_positions array)
        const isFullSnapshot = Array.isArray(data.closed_positions)

        // Debug logging to trace P&L update issues
        // Enable with: localStorage.setItem('debug_websocket', 'true')
        if (data.open_positions?.length > 0 && localStorage.getItem('debug_websocket') === 'true') {
          console.log('[WS] PositionsSnapshotEvent received:', {
            type: isFullSnapshot ? 'full' : 'lightweight',
            openPositions: data.open_positions.length,
            summary: data.summary,
            timestamp: new Date().toISOString(),
          })
        }

        if (isFullSnapshot) {
          // Full snapshot from trade lifecycle events - replace all
          if (data.open_positions) {
            positionsStore.setOpenPositions(data.open_positions)
          }
          if (data.closed_positions) {
            positionsStore.setClosedPositions(data.closed_positions)
          }
          if (data.pending_orders) {
            positionsStore.setPendingOrders(data.pending_orders)
          }
        } else {
          // Lightweight P&L update - MERGE into existing positions
          if (data.open_positions) {
            data.open_positions.forEach(
              (
                update: {
                  id: string
                  current_price?: number
                  points?: number
                  pnl_pct?: number
                  pnl_dollars?: number
                  peak_pnl_pct?: number
                  peak_pnl_dollars?: number
                  max_drawdown_pct?: number
                  max_drawdown_dollars?: number
                  price_updated_at?: string
                },
              ) => {
                positionsStore.updatePosition(update.id, update)
              },
            )
          }
        }

        // Summary always gets updated
        if (data.summary) {
          positionsStore.setSummary(data.summary)
        }

        // Update system store with prices
        if (data.current_price) {
          updatePrice('SPX', data.current_price)
        }
        if (data.ticker_prices) {
          useSystemStore.getState().updateTickerPrices(data.ticker_prices)
        }
      },

      // Trade Lifecycle Events - fetch fresh data from REST API (authoritative source)
      TradePendingEvent: (data) => {
        console.log('[App] Trade pending:', data)
        fetchAll() // REST authoritative - fetch complete data
      },

      TradeTriggeredEvent: (data) => {
        console.log('[App] Trade triggered:', data)
        fetchAll() // REST authoritative - fetch complete data
      },

      TradeOpenedEvent: (data) => {
        console.log('[App] Trade opened:', data)
        fetchAll() // REST authoritative - fetch complete data
      },

      TradeClosedEvent: (data) => {
        console.log('[App] Trade closed:', data)
        fetchAll() // REST authoritative - fetch complete data
      },

      TradeScaleOutEvent: (data) => {
        console.log('[App] Trade scale-out:', data)
        fetchAll() // REST authoritative - fetch complete data
      },

      TradeSettingsChangedEvent: (data) => {
        console.log('[App] Trade updated:', data)
        // For individual position updates
        if (data.id) {
          updatePosition(data.id, data)
        }
      },

      // Alert Events
      TradeAlertQualifiedEvent: (data) => {
        console.log('[App] Trade alert qualified:', data.message)
        addAlert({
          id: data.alert_id,
          ticker: data.ticker,
          source: data.source,
          message: data.message,
          direction: data.direction || 'bullish',
          confidence: data.qualified_confidence,
          price: data.price,
          alert_type: 'trade_alert',
          icons: data.icons,
          timestamp: data.timestamp,
          raw_score: data.raw_confidence,
          qualified_score: data.qualified_confidence,
          qualification_details: data.qualification_details,
          has_trade: data.trade_opened,
        })
      },

      TradeAlertDisqualifiedEvent: (data) => {
        console.log(
          '[App] Trade alert disqualified:',
          data.message,
          '-',
          data.disqualification_reason,
        )
        addAlert({
          id: data.alert_id,
          ticker: data.ticker,
          source: data.source,
          message: data.message,
          direction: data.direction || 'bullish',
          confidence: data.qualified_confidence,
          price: data.price,
          alert_type: 'trade_alert',
          icons: data.icons,
          timestamp: data.timestamp,
          raw_score: data.raw_confidence,
          qualified_score: data.qualified_confidence,
          qualification_details: data.qualification_details,
          has_trade: false,
        })
      },

      // Market Events
      MarketConditionsChangedEvent: (data) => {
        console.log('[App] Market conditions changed:', data)
        // TODO: Update conditions store if needed
      },

      GapDetectedEvent: (data) => {
        console.log('[App] Gap detected:', data)
        // Only track SPX gaps
        if (data.ticker === 'SPX') {
          useSystemStore.getState().setGaps([data])
        }
      },

      // Error Events
      ErrorRaisedEvent: (data) => {
        console.error('[App] Server error:', data.message, data.context ? `(${data.context})` : '')
        addError({
          id: data.id,
          message: data.message,
          timestamp: data.timestamp || new Date().toISOString(),
          context: data.context,
          severity: data.severity,
          error_code: data.error_code,
          details: data.details,
          traceback: data.traceback,
        })

        // Show toast notification for critical errors
        if (data.severity === 'critical') {
          toast.error(data.message, {
            description: data.context ? `Context: ${data.context}` : undefined,
            duration: 10000,
          })
        }
      },

      // Confirmation Events
      TradeConfirmationRequiredEvent: (data) => {
        console.log('[App] Trade confirmation required:', data)
        setPendingTrade({
          alert_id: data.alert_id,
          alert: data.alert,
          qualified_confidence: data.qualified_confidence,
          qualification_tags: data.qualification_tags,
          reason: data.reason,
        })
      },
    })

    // Cleanup on unmount
    return () => {
      wsService.disconnect()
      schedulerService.stop()
    }
  }, [
    updatePosition,
    fetchAll,
    setConnected,
    updatePrice,
    addAlert,
    addError,
    setPendingTrade,
  ])

  return {
    isConnected: wsService.isConnected(),
  }
}
