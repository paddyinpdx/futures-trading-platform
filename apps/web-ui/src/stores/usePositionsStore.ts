import { create } from 'zustand'
import type { Position, PositionsPnL } from '@/api/types'
import { api } from '@/api/client'
import { useSystemStore } from './useSystemStore'

interface PositionsStore {
  openPositions: Position[]
  closedPositions: Position[]
  summary: PositionsPnL | null
  loading: boolean
  error: string | null

  fetchOpenPositions: () => Promise<void>
  fetchClosedPositions: () => Promise<void>
  fetchSummary: () => Promise<void>
  fetchAll: () => Promise<void>
  updatePosition: (id: string, updates: Partial<Position>) => void
  setOpenPositions: (positions: Position[]) => void
  setClosedPositions: (positions: Position[]) => void
  setSummary: (summary: PositionsPnL) => void
}

export const usePositionsStore = create<PositionsStore>((set) => ({
  openPositions: [],
  closedPositions: [],
  summary: null,
  loading: false,
  error: null,

  fetchOpenPositions: async () => {
    set({ loading: true, error: null })
    try {
      const { positions, current_price, open_price, open_price_timestamp, ticker_prices } = await api.getOpenPositions()
      set({ openPositions: positions, loading: false })
      // Update system store with current SPX price and opening price
      if (current_price) {
        useSystemStore.getState().updatePrice(
          'SPX',
          current_price,
          open_price ?? undefined,
          open_price_timestamp ?? undefined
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
      const closedPositions = await api.getClosedPositions()
      set({ closedPositions })
    } catch (error) {
      set({ error: (error as Error).message })
    }
  },

  fetchSummary: async () => {
    try {
      const summary = await api.getPositionsSummary()
      set({ summary })
    } catch (error) {
      set({ error: (error as Error).message })
    }
  },

  fetchAll: async () => {
    set({ loading: true, error: null })
    try {
      const [openPositionsData, closedPositions, summary] = await Promise.all([
        api.getOpenPositions(),
        api.getClosedPositions(),
        api.getPositionsSummary(),
      ])
      set({
        openPositions: openPositionsData.positions,
        closedPositions,
        summary,
        loading: false
      })
      // Update system store with current SPX price and opening price
      if (openPositionsData.current_price) {
        useSystemStore.getState().updatePrice(
          'SPX',
          openPositionsData.current_price,
          openPositionsData.open_price ?? undefined,
          openPositionsData.open_price_timestamp ?? undefined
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
      openPositions: state.openPositions.map((p) =>
        p.id === id ? { ...p, ...updates } : p
      ),
    }))
  },

  setOpenPositions: (positions) => {
    set({ openPositions: positions })
  },

  setClosedPositions: (positions) => {
    set({ closedPositions: positions })
  },

  setSummary: (summary) => {
    set({ summary })
  },
}))
