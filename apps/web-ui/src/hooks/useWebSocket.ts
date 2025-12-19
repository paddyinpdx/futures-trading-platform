import { useEffect } from 'react'
import { wsService } from '@/services/websocket'
import { audioService } from '@/services/audio'
import { usePositionsStore } from '@/stores/usePositionsStore'
import { useAlertsStore } from '@/stores/useAlertsStore'
import { useSystemStore } from '@/stores/useSystemStore'

export function useWebSocket() {
  const { updatePosition, fetchPositions, fetchPnL } = usePositionsStore()
  const { addAlert } = useAlertsStore()
  const { setConnected, updatePrice } = useSystemStore()

  useEffect(() => {
    const wsUrl = import.meta.env.DEV
      ? 'ws://localhost:8001'
      : `ws://${window.location.host}`

    wsService.connect(wsUrl, {
      onConnect: () => {
        console.log('[App] WebSocket connected')
        setConnected(true)
        // Fetch initial data
        fetchPositions()
        fetchPnL()
      },

      onDisconnect: () => {
        console.log('[App] WebSocket disconnected')
        setConnected(false)
      },

      onError: (error) => {
        console.error('[App] WebSocket error:', error)
      },

      onAudio: async (message) => {
        console.log('[App] Audio received:', message.text)
        await audioService.play(message.audio)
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
    }
  }, [updatePosition, fetchPositions, fetchPnL, setConnected, updatePrice, addAlert])

  return {
    isConnected: wsService.isConnected(),
  }
}
