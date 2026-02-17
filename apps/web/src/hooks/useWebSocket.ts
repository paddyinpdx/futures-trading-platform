import { api } from '@/api/client'
import type { Position } from '@/api/types'
import { audioService } from '@/services/audio'
import { getAccessToken } from '@/services/auth'
import { configService, log } from '@/services/config'
import { schedulerService } from '@/services/scheduler'
import { wsService } from '@/services/websocket'
import { useAlertsStore } from '@/stores/useAlertsStore'
import { usePendingTradeStore } from '@/stores/usePendingTradeStore'
import { usePositionsStore } from '@/stores/usePositionsStore'
import { useSystemStore } from '@/stores/useSystemStore'
import { useEffect } from 'react'

export function useWebSocket() {
  const { updatePosition, fetchAll } = usePositionsStore()
  const { addAlert } = useAlertsStore()
  const { setConnected, updatePrice } = useSystemStore()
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

    // Build WebSocket URL — in production, include auth token
    const buildWsUrl = async () => {
      if (import.meta.env.DEV) return 'ws://localhost:8001'
      const token = await getAccessToken()
      const base = `wss://${window.location.host}/ws`
      return token ? `${base}?token=${token}` : base
    }

    buildWsUrl().then((wsUrl) => {
      log(`Connecting to WebSocket at ${wsUrl.split('?')[0]}...`)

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
          if (
            data.open_positions?.length > 0 && localStorage.getItem('debug_websocket') === 'true'
          ) {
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
              positionsStore.setOpenPositions(data.open_positions as unknown as Position[])
            }
            if (data.closed_positions) {
              positionsStore.setClosedPositions(data.closed_positions as unknown as Position[])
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
            positionsStore.setSummary({
              ...data.summary,
              exit_breakdown: data.summary.exit_breakdown ?? {},
            })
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
        TradePendingEvent: () => {
          fetchAll()
        },

        TradeTriggeredEvent: () => {
          fetchAll()
        },

        TradeOpenedEvent: () => {
          fetchAll()
        },

        TradeClosedEvent: () => {
          fetchAll()
        },

        TradeScaleOutEvent: () => {
          fetchAll()
        },

        TradeSettingsChangedEvent: (data) => {
          if (data.id) {
            updatePosition(data.id, data)
          }
        },

        // Alert Events
        TradeAlertQualifiedEvent: (data) => {
          addAlert({
            id: data.alert_id,
            ticker: data.ticker,
            source: data.source,
            message: data.message,
            direction: data.direction ?? 'bullish',
            price: data.price,
            alert_type: 'trade',
            icons: data.icons,
            timestamp: data.timestamp,
            qualification_details: data.qualification_details,
            has_trade: data.trade_opened,
          })
        },

        TradeAlertDisqualifiedEvent: (data) => {
          addAlert({
            id: data.alert_id,
            ticker: data.ticker,
            source: data.source,
            message: data.message,
            direction: data.direction ?? 'bullish',
            price: data.price,
            alert_type: 'trade',
            icons: data.icons,
            timestamp: data.timestamp,
            qualification_details: data.qualification_details,
            has_trade: false,
          })
        },

        // Market Events
        MarketConditionsChangedEvent: () => {
          // Conditions are displayed via REST API fetch, no action needed
        },

        GapDetectedEvent: (data) => {
          if (data.ticker === 'SPX') {
            useSystemStore.getState().setGaps([{
              ticker: data.ticker,
              distance: data.gap_size,
              direction: data.gap_type === 'gap_up' ? 'up' as const : 'down' as const,
              fill_price: data.previous_close,
              created_at: data.timestamp,
            }])
          }
        },

        // Confirmation Events
        TradeConfirmationRequiredEvent: (data) => {
          setPendingTrade({
            alert_id: data.alert_id,
            alert: data.alert,
            qualification_tags: data.qualification_tags,
            reason: data.reason,
          })
        },
      })
    }) // end buildWsUrl().then()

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
    setPendingTrade,
  ])

  return {
    isConnected: wsService.isConnected(),
  }
}
