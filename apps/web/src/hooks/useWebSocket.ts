import { useEffect } from 'react'
import { toast } from 'sonner'
import { wsService } from '@/services/websocket'
import { audioService } from '@/services/audio'
import { configService, log } from '@/services/config'
import { schedulerService } from '@/services/scheduler'
import { api } from '@/api/client'
import { usePositionsStore } from '@/stores/usePositionsStore'
import { useAlertsStore } from '@/stores/useAlertsStore'
import { useSystemStore } from '@/stores/useSystemStore'
import { useErrorStore } from '@/stores/useErrorStore'
import { usePendingTradeStore } from '@/stores/usePendingTradeStore'

export function useWebSocket() {
  const { updatePosition, fetchAll } = usePositionsStore()
  const { addAlert } = useAlertsStore()
  const { setConnected, updatePrice, setMockTime } = useSystemStore()
  const { addError } = useErrorStore()
  const { setPendingTrade } = usePendingTradeStore()

  useEffect(() => {
    // Try to enable audio (may be suspended until user interaction)
    audioService.enable().catch((error) => {
      console.error('Failed to enable audio:', error)
    })

    // Check for mock time mode on startup
    api.getStatus()
      .then((data) => {
        if (data.mock_time_enabled) {
          setMockTime(true, data.mock_time)
        }
      })
      .catch((error) => {
        console.error('Failed to fetch status:', error)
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

      // Position Events
      PositionsSnapshotEvent: (data) => {
        // Update all position data from snapshot
        const positionsStore = usePositionsStore.getState()
        if (data.open_positions) {
          positionsStore.setOpenPositions(data.open_positions)
        }
        if (data.closed_positions) {
          positionsStore.setClosedPositions(data.closed_positions)
        }
        if (data.pending_orders) {
          positionsStore.setPendingOrders(data.pending_orders)
        }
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

      // Trade Lifecycle Events
      TradePendingEvent: (data) => {
        console.log('[App] Trade pending:', data)
        // Positions snapshot will be sent separately
      },

      TradeTriggeredEvent: (data) => {
        console.log('[App] Trade triggered:', data)
        // Positions snapshot will be sent separately
      },

      TradeOpenedEvent: (data) => {
        console.log('[App] Trade opened:', data)
        // Positions snapshot will be sent separately
      },

      TradeClosedEvent: (data) => {
        console.log('[App] Trade closed:', data)
        // Positions snapshot will be sent separately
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
        console.log('[App] Trade alert disqualified:', data.message, '-', data.disqualification_reason)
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
    setMockTime,
    addAlert,
    addError,
    setPendingTrade,
  ])

  return {
    isConnected: wsService.isConnected(),
  }
}
