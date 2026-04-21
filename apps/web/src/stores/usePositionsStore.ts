import { api } from '@/api/client'
import type { Position, PositionsPnL } from '@/api/types'
import { create } from 'zustand'
import { useSystemStore } from './useSystemStore'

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
  pendingOrders: Position[]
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
  setPendingOrders: (orders: Position[]) => void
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
      const { excludeBacktest } = get()
      const { positions, current_price, open_price, open_price_timestamp, ticker_prices } =
        await api.getOpenPositions(excludeBacktest || undefined)
      set({ openPositions: positions, loading: false })
      if (current_price) {
        useSystemStore.getState().updatePrice(
          'SPX',
          current_price,
          open_price ?? undefined,
          open_price_timestamp ?? undefined,
        )
      }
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
      // Scope date-filtered queries to the RTH session the user is viewing.
      // Without this, after 15:00 PT the backend defaults to the next session.
      const dateParam = useSystemStore.getState().globalDate
      const [openPositionsData, closedPositionsData, pendingOrdersData, statsData] = await Promise
        .all([
          api.getOpenPositions(excludeParam),
          api.getClosedPositions(dateParam, excludeParam),
          api.getPendingOrders(),
          api.getTradeStats(dateParam, excludeParam),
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
      if (openPositionsData.current_price) {
        useSystemStore.getState().updatePrice(
          'SPX',
          openPositionsData.current_price,
          openPositionsData.open_price ?? undefined,
          openPositionsData.open_price_timestamp ?? undefined,
        )
      }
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
