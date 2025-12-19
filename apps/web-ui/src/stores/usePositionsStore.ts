import { create } from 'zustand'
import type { Position, PositionsPnL } from '@/api/types'
import { api } from '@/api/client'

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
      const openPositions = await api.getOpenPositions()
      set({ openPositions, loading: false })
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
      const [openPositions, closedPositions, summary] = await Promise.all([
        api.getOpenPositions(),
        api.getClosedPositions(),
        api.getPositionsSummary(),
      ])
      set({ openPositions, closedPositions, summary, loading: false })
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
}))
