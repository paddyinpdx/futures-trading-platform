import { create } from 'zustand'
import type { Alert } from '@/api/types'
import { api } from '@/api/client'

interface AlertsStore {
  alerts: Alert[]
  loading: boolean
  error: string | null
  filter: string | null

  fetchAlerts: () => Promise<void>
  setFilter: (filter: string | null) => void
  addAlert: (alert: Alert) => void
}

export const useAlertsStore = create<AlertsStore>((set, get) => ({
  alerts: [],
  loading: false,
  error: null,
  filter: null,

  fetchAlerts: async () => {
    set({ loading: true, error: null })
    try {
      const alerts = await api.getAlerts(100, 0, get().filter || undefined)
      set({ alerts, loading: false })
    } catch (error) {
      set({ error: (error as Error).message, loading: false })
    }
  },

  setFilter: (filter) => {
    set({ filter })
    get().fetchAlerts()
  },

  addAlert: (alert) => {
    set((state) => ({
      alerts: [alert, ...state.alerts]
    }))
  },
}))
