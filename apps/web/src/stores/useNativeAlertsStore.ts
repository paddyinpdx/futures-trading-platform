import { api } from '@/api/client'
import type { Alert } from '@/api/types'
import { create } from 'zustand'

interface NativeAlertsStore {
  alerts: Alert[]
  loading: boolean
  error: string | null

  fetchNativeAlerts: (startDate?: string, endDate?: string, hoursFilter?: string) => Promise<void>
  addNativeAlert: (alert: Alert) => void
}

export const useNativeAlertsStore = create<NativeAlertsStore>((set) => ({
  alerts: [],
  loading: false,
  error: null,

  fetchNativeAlerts: async (startDate, endDate, hoursFilter) => {
    set({ loading: true, error: null })
    try {
      let start = startDate
      let end = endDate
      if (!start && !end) {
        const t = new Date()
        const todayStr = `${t.getFullYear()}-${String(t.getMonth() + 1).padStart(2, '0')}-${
          String(t.getDate()).padStart(2, '0')
        }`
        start = todayStr
        end = todayStr
      }
      const limit = startDate && endDate ? 500 : 100
      // getAlerts positional args: limit, offset, alertType, start, end, profile, hours,
      // excludeBacktest, backtestRunId, native
      const result = await api.getAlerts(
        limit,
        0,
        'trade',
        start,
        end,
        undefined,
        hoursFilter,
        undefined,
        undefined,
        true,
      )
      set({ alerts: result.items, loading: false })
    } catch (error) {
      set({ error: (error as Error).message, loading: false })
    }
  },

  addNativeAlert: (alert) => {
    set((state) => {
      if (state.alerts.some((a) => a.id === alert.id)) return state
      return { alerts: [alert, ...state.alerts].slice(0, 100) }
    })
  },
}))
