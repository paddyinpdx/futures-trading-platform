import { useEffect } from 'react'
import { wsService } from '@/services/websocket'
import { audioService } from '@/services/audio'
import { configService, log } from '@/services/config'
import { schedulerService } from '@/services/scheduler'
import { usePositionsStore } from '@/stores/usePositionsStore'
import { useAlertsStore } from '@/stores/useAlertsStore'
import { useSystemStore } from '@/stores/useSystemStore'

export function useWebSocket() {
  const { updatePosition, fetchPositions, fetchPnL } = usePositionsStore()
  const { addAlert } = useAlertsStore()
  const { setConnected, updatePrice } = useSystemStore()

  useEffect(() => {
    // Try to enable audio (may be suspended until user interaction)
    audioService.enable().catch((error) => {
      console.error('Failed to enable audio:', error)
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
        fetchPositions()
        fetchPnL()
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

      trade_update: (data) => {
        console.log('[App] Trade update:', data)
        // Refresh positions when trade opens/closes
        fetchPositions()
        fetchPnL()
      },

      position_update: (data) => {
        console.log('[App] Position update:', data.id, data.pnl_pct)
        // Update individual position in store
        updatePosition(data.id, {
          current_option_price: data.current_option_price,
          pnl_pct: data.pnl_pct,
          pnl_dollars: data.pnl_dollars,
          peak_pnl_pct: data.peak_pnl_pct,
          max_drawdown_pct: data.max_drawdown_pct,
        })
      },

      price_update: (data) => {
        console.log('[App] Price update:', data.ticker, data.price)
        updatePrice(data.ticker, data.price)
      },

      alert: (data) => {
        console.log('[App] Alert received:', data.message)
        addAlert(data)
      },
    })

    // Cleanup on unmount
    return () => {
      wsService.disconnect()
      schedulerService.stop()
    }
  }, [updatePosition, fetchPositions, fetchPnL, setConnected, updatePrice, addAlert])

  return {
    isConnected: wsService.isConnected(),
  }
}
