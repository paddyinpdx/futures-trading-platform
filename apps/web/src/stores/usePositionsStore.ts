import { api } from '@/api/client'
import type { Position, PositionsPnL } from '@/api/types'
import { create } from 'zustand'
import { useSystemStore } from './useSystemStore'

export interface PendingOrder {
  id: string
  opened_at?: string
  ticker: string
  direction: string
  status: string
  limit_price: number | null
  entry_price_mode?: string
  quantity?: number
  trading_account?: string
  target_mode?: string | null
  price_profit_target?: number | null
  price_stop_loss?: number | null
  is_live?: boolean
  approval_required?: boolean
  /** Why pending order was cancelled (null if still active) */
  exit_reason?: 'cancelled' | 'eod_pending' | 'invalidated' | null
  /** Exit settings including targets */
  exit_settings?: {
    stop_loss?: {
      initial?: number
      tighter?: { enabled: boolean; stop_points: number; trigger_points: number }
    }
    targets?: Array<
      { points: number; quantity: number; level: string; origin: string; status: string }
    >
  } | null
}

export interface PinnedRun {
  id: string
  dateStart: string
  dateEnd: string
}

interface PositionsStore {
  openPositions: Position[]
  closedPositions: Position[]
  carriedOverPositions: Position[]
  stuckClosing: Position[]
  pendingOrders: PendingOrder[]
  summary: PositionsPnL | null
  loading: boolean
  error: string | null
  excludeBacktest: boolean
  backtestRunId: string | null
  pinnedRun: PinnedRun | null

  fetchOpenPositions: () => Promise<void>
  fetchClosedPositions: () => Promise<void>
  fetchPendingOrders: () => Promise<void>
  fetchSummary: () => Promise<void>
  fetchAll: () => Promise<void>
  updatePosition: (id: string, updates: Partial<Position>) => void
  setOpenPositions: (positions: Position[]) => void
  setClosedPositions: (positions: Position[]) => void
  setCarriedOverPositions: (positions: Position[]) => void
  setPendingOrders: (orders: PendingOrder[]) => void
  setSummary: (summary: PositionsPnL) => void
  setExcludeBacktest: (value: boolean) => void
  setBacktestRunId: (id: string | null) => void
  setPinnedRun: (run: PinnedRun | null) => void
}

export const usePositionsStore = create<PositionsStore>((set, get) => ({
  openPositions: [],
  closedPositions: [],
  carriedOverPositions: [],
  stuckClosing: [],
  pendingOrders: [],
  summary: null,
  loading: false,
  error: null,
  excludeBacktest: true,
  backtestRunId: null,
  pinnedRun: null,

  fetchOpenPositions: async () => {
    set({ loading: true, error: null })
    try {
      const { positions, current_price, open_price, open_price_timestamp, ticker_prices } =
        await api.getOpenPositions()
      set({ openPositions: positions, loading: false })
      // Update system store with current SPX price and opening price
      if (current_price) {
        useSystemStore.getState().updatePrice(
          'SPX',
          current_price,
          open_price ?? undefined,
          open_price_timestamp ?? undefined,
        )
      }
      // Update ticker prices for all three tickers
      if (ticker_prices) {
        useSystemStore.getState().updateTickerPrices(ticker_prices)
      }
    } catch (error) {
      set({ error: (error as Error).message, loading: false })
    }
  },

  fetchClosedPositions: async () => {
    try {
      const { excludeBacktest } = get()
      const { trades, carried_over, stuck_closing } = await api.getClosedPositions(
        undefined,
        excludeBacktest || undefined,
      )
      set({
        closedPositions: trades,
        carriedOverPositions: carried_over,
        stuckClosing: stuck_closing,
      })
    } catch (error) {
      set({ error: (error as Error).message })
    }
  },

  fetchPendingOrders: async () => {
    try {
      const { pending_trades } = await api.getPendingOrders()
      set({ pendingOrders: pending_trades })
    } catch (error) {
      set({ error: (error as Error).message })
    }
  },

  fetchSummary: async () => {
    try {
      const { excludeBacktest } = get()
      const stats = await api.getTradeStats(undefined, excludeBacktest || undefined)
      set({
        summary: {
          open_count: stats.open_count,
          closed_count: stats.total_trades,
          total_pnl_dollars: stats.total_pnl_dollars,
          total_points: stats.total_points,
          exit_breakdown: stats.exit_breakdown,
        },
      })
    } catch (error) {
      set({ error: (error as Error).message })
    }
  },

  fetchAll: async () => {
    set({ loading: true, error: null })
    try {
      const { excludeBacktest } = get()
      const excludeParam = excludeBacktest || undefined
      const [openPositionsData, closedPositionsData, pendingOrdersData, statsData] = await Promise
        .all([
          api.getOpenPositions(),
          api.getClosedPositions(undefined, excludeParam),
          api.getPendingOrders(),
          api.getTradeStats(undefined, excludeParam),
        ])
      set({
        openPositions: openPositionsData.positions,
        closedPositions: closedPositionsData.trades,
        carriedOverPositions: closedPositionsData.carried_over,
        stuckClosing: closedPositionsData.stuck_closing,
        pendingOrders: pendingOrdersData.pending_trades,
        summary: {
          open_count: statsData.open_count,
          closed_count: statsData.total_trades,
          total_pnl_dollars: statsData.total_pnl_dollars,
          total_points: statsData.total_points,
          exit_breakdown: statsData.exit_breakdown,
        },
        loading: false,
      })
      // Update system store with current SPX price and opening price
      if (openPositionsData.current_price) {
        useSystemStore.getState().updatePrice(
          'SPX',
          openPositionsData.current_price,
          openPositionsData.open_price ?? undefined,
          openPositionsData.open_price_timestamp ?? undefined,
        )
      }
      // Update ticker prices for all three tickers
      if (openPositionsData.ticker_prices) {
        useSystemStore.getState().updateTickerPrices(openPositionsData.ticker_prices)
      }
    } catch (error) {
      set({ error: (error as Error).message, loading: false })
    }
  },

  updatePosition: (id, updates) => {
    set((state) => ({
      openPositions: state.openPositions.map((p) => p.id === id ? { ...p, ...updates } : p),
    }))
  },

  setOpenPositions: (positions) => {
    set({ openPositions: positions })
  },

  setClosedPositions: (positions) => {
    set({ closedPositions: positions })
  },

  setCarriedOverPositions: (positions) => {
    set({ carriedOverPositions: positions })
  },

  setPendingOrders: (orders) => {
    set({ pendingOrders: orders })
  },

  setSummary: (summary) => {
    set({ summary })
  },

  setExcludeBacktest: (value) => {
    set({ excludeBacktest: value })
  },

  setBacktestRunId: (id) => {
    set({ backtestRunId: id })
  },

  setPinnedRun: (run) => {
    set({ pinnedRun: run })
  },
}))
