import { create } from 'zustand'
import type { Position, PositionsPnL } from '@/api/types'
import { api } from '@/api/client'

interface PositionsStore {
  positions: Position[]
  pnl: PositionsPnL | null
  loading: boolean
  error: string | null

  fetchPositions: () => Promise<void>
  fetchPnL: () => Promise<void>
  updatePosition: (id: string, updates: Partial<Position>) => void
  setPositions: (positions: Position[]) => void
}

export const usePositionsStore = create<PositionsStore>((set) => ({
  positions: [],
  pnl: null,
  loading: false,
  error: null,

  fetchPositions: async () => {
    set({ loading: true, error: null })
    try {
      const positions = await api.getPositions()
      set({ positions, loading: false })
    } catch (error) {
      set({ error: (error as Error).message, loading: false })
    }
  },

  fetchPnL: async () => {
    try {
      const pnl = await api.getPositionsPnL()
      set({ pnl })
    } catch (error) {
      set({ error: (error as Error).message })
    }
  },

  updatePosition: (id, updates) => {
    set((state) => ({
      positions: state.positions.map((p) =>
        p.id === id ? { ...p, ...updates } : p
      ),
    }))
  },

  setPositions: (positions) => {
    set({ positions })
  },
}))
