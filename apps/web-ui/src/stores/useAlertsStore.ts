import { create } from 'zustand'
import type { Alert } from '@/api/types'
import { api } from '@/api/client'

interface AlertsStore {
  alerts: Alert[]
  loading: boolean
  error: string | null
  dateRange: { start: string; end: string } | null

  fetchAlerts: (startDate?: string, endDate?: string) => Promise<void>
  addAlert: (alert: Alert) => void
  clearAlerts: () => void
  getTodayAlertsCount: () => number
}

// Helper to check if alert is from today
const isToday = (timestamp: string) => {
  const alertDate = new Date(timestamp)
  const today = new Date()
  return (
    alertDate.getDate() === today.getDate() &&
    alertDate.getMonth() === today.getMonth() &&
    alertDate.getFullYear() === today.getFullYear()
  )
}

// Helper to filter out unwanted system alerts
const shouldShowAlert = (alert: Alert) => {
  // Only filter out specific system messages, keep everything else
  if (alert.message?.includes('No trades completed today')) return false
  if (alert.message?.includes('EOD triggered')) return false
  return true
}

export const useAlertsStore = create<AlertsStore>((set, get) => ({
  alerts: [],
  loading: false,
  error: null,
  dateRange: null,

  fetchAlerts: async (startDate?: string, endDate?: string) => {
    set({ loading: true, error: null })
    try {
      // Set date range if provided, otherwise default to today
      const dateRange = startDate && endDate ? { start: startDate, end: endDate } : null
      set({ dateRange })

      // Fetch alerts with increased limit for date ranges
      const limit = dateRange ? 500 : 100
      const alerts = await api.getAlerts(limit, 0, undefined)

      // Filter out unwanted system alerts
      let filteredAlerts = alerts.filter(shouldShowAlert)

      // Filter by date range if specified, otherwise filter to today only
      if (dateRange) {
        const start = new Date(dateRange.start)
        const end = new Date(dateRange.end)
        end.setHours(23, 59, 59, 999) // End of day

        filteredAlerts = filteredAlerts.filter((alert) => {
          const alertDate = new Date(alert.timestamp)
          return alertDate >= start && alertDate <= end
        })
      } else {
        // Default: only show today's alerts
        filteredAlerts = filteredAlerts.filter((alert) => isToday(alert.timestamp))
      }

      set({ alerts: filteredAlerts, loading: false })
    } catch (error) {
      set({ error: (error as Error).message, loading: false })
    }
  },

  addAlert: (alert) => {
    // Filter out unwanted system alerts
    if (!shouldShowAlert(alert)) return

    set((state) => {
      // Check if alert already exists (deduplication)
      if (state.alerts.some((a) => a.id === alert.id)) {
        return state // Don't add duplicate
      }

      return {
        alerts: [alert, ...state.alerts]
      }
    })
  },

  clearAlerts: () => {
    set({ alerts: [] })
  },

  getTodayAlertsCount: () => {
    const { alerts } = get()
    // Only count tradeable alerts (with confidence > 0)
    return alerts.filter((alert) =>
      isToday(alert.timestamp) &&
      alert.confidence != null &&
      alert.confidence > 0
    ).length
  },
}))
