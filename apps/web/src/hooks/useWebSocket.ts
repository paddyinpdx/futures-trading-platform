import { useEffect } from 'react'
import { wsService } from '@/services/websocket'
import { audioService } from '@/services/audio'
import { configService, log } from '@/services/config'
import { schedulerService } from '@/services/scheduler'
import { usePositionsStore } from '@/stores/usePositionsStore'
import { useAlertsStore } from '@/stores/useAlertsStore'
import { useSystemStore } from '@/stores/useSystemStore'
import { useErrorStore } from '@/stores/useErrorStore'
import { useSimulatorStore } from '@/stores/useSimulatorStore'
import { usePendingTradeStore } from '@/stores/usePendingTradeStore'

export function useWebSocket() {
  const { updatePosition, fetchAll } = usePositionsStore()
  const { addAlert } = useAlertsStore()
  const { setConnected, updatePrice, setMockTime } = useSystemStore()
  const { addError } = useErrorStore()
  const { setProgress, setSummary, setGapReport, addEvent, setStatus } = useSimulatorStore()
  const { setPendingTrade } = usePendingTradeStore()

  useEffect(() => {
    // Try to enable audio (may be suspended until user interaction)
    audioService.enable().catch((error) => {
      console.error('Failed to enable audio:', error)
    })

    // Check for mock time mode on startup
    const apiUrl = import.meta.env.DEV
      ? 'http://localhost:8000'
      : `http://${window.location.host}`

    fetch(`${apiUrl}/health`)
      .then((res) => res.json())
      .then((data) => {
        if (data.mock_time_enabled) {
          setMockTime(true, data.mock_time)
        }
        if (data.gaps) {
          useSystemStore.getState().setGaps(data.gaps)
        }
      })
      .catch((error) => {
        console.error('Failed to fetch status:', error)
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

      positions_snapshot: (data) => {
        console.log('[App] Positions snapshot received')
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

      trade_update: (data) => {
        console.log('[App] Trade update:', data)
        // Trade updates now include full snapshot, no need to fetch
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
          price_updated_at: data.price_updated_at,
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

      error: (data) => {
        console.error('[App] Server error:', data.message)
        addError({
          message: data.message,
          timestamp: data.timestamp || new Date().toISOString(),
        })
      },

      trade_confirmation_required: (data) => {
        console.log('[App] Trade confirmation required:', data)
        setPendingTrade({
          alert_id: data.alert_id,
          alert: data.alert,
          qualified_confidence: data.qualified_confidence,
          qualification_tags: data.qualification_tags,
          reason: data.reason,
        })
      },

      gap_detected: (data) => {
        console.log('[App] Gap detected:', data)
        // Add new gap to store
        const currentGaps = useSystemStore.getState().gaps
        const newGaps = [data, ...currentGaps.filter(g => g.ticker !== data.ticker)]
        useSystemStore.getState().setGaps(newGaps)
      },

      // Replay/Simulator specific messages
      replay_progress: (data) => {
        console.log('[App] Replay progress:', data)
        setProgress({
          currentTime: data.current_time,
          progress: data.progress,
          openTrades: data.open_trades,
          sessionPnl: data.session_pnl,
          tradesOpened: data.trades_opened,
          tradesClosed: data.trades_closed,
        })
      },

      replay_started: (data) => {
        console.log('[App] Replay started:', data)
        setStatus('running')
        // Clear alerts so counter starts at 0 and increases during simulation
        useAlertsStore.getState().clearAlerts()
      },

      replay_paused: (data) => {
        console.log('[App] Replay paused:', data)
        setStatus('paused')
      },

      replay_resumed: (data) => {
        console.log('[App] Replay resumed:', data)
        setStatus('running')
      },

      replay_stopped: (data) => {
        console.log('[App] Replay stopped:', data)
        setStatus('stopped')

        // Set summary if provided
        if (data.summary) {
          setSummary({
            tradesOpened: data.summary.trades_opened,
            tradesClosed: data.summary.trades_closed,
            winRate: data.summary.win_rate,
            totalPnl: data.summary.total_pnl,
            avgPnl: data.summary.avg_pnl,
            largestWin: data.summary.largest_win,
            largestLoss: data.summary.largest_loss,
            durationSimulated: data.summary.duration_simulated,
          })
        }
      },

      replay_gaps_detected: (data) => {
        console.log('[App] Replay gaps detected:', data)
        if (data.gap_report) {
          setGapReport(data.gap_report)
        }
      },

      replay_alert_processed: (data) => {
        console.log('[App] Replay alert processed:', data)
        addEvent({
          timestamp: data.timestamp,
          type: 'alert',
          data: data.alert,
        })
        // Add to alerts store (uses replay timestamp, not historical)
        addAlert(data.alert)
      },

      replay_trade_opened: (data) => {
        console.log('[App] Replay trade opened:', data)
        addEvent({
          timestamp: data.timestamp,
          type: 'trade_opened',
          data: data.trade,
        })
        fetchAll() // Refresh positions
      },

      replay_trade_closed: (data) => {
        console.log('[App] Replay trade closed:', data)
        addEvent({
          timestamp: data.timestamp,
          type: 'trade_closed',
          data: data.trade,
        })
        fetchAll() // Refresh positions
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
    setProgress,
    setSummary,
    setGapReport,
    addEvent,
    setStatus,
  ])

  return {
    isConnected: wsService.isConnected(),
  }
}
