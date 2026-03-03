import { api } from '@/api/client'
import type { Alert, SourceFilterInfo } from '@/api/types'
import { create } from 'zustand'

interface AlertsStore {
  alerts: Alert[]
  loading: boolean
  error: string | null
  dateRange: { start: string; end: string } | null
  sourceFilter: SourceFilterInfo | null

  fetchAlerts: (
    startDate?: string,
    endDate?: string,
    profileName?: string,
    hoursFilter?: string,
    excludeBacktest?: boolean,
    backtestRunId?: string,
  ) => Promise<void>
  addAlert: (alert: Alert) => void
  clearAlerts: () => void
  getTodayAlertsCount: () => number
}

// Helper to check if alert is from today (PT timezone)
const isToday = (timestamp: string) => {
  const alertDate = new Date(timestamp)
  const today = new Date()

  // Convert both dates to PT (America/Los_Angeles) for comparison
  const ptDateStr = alertDate.toLocaleDateString('en-US', { timeZone: 'America/Los_Angeles' })
  const ptTodayStr = today.toLocaleDateString('en-US', { timeZone: 'America/Los_Angeles' })

  return ptDateStr === ptTodayStr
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
  sourceFilter: null,

  fetchAlerts: async (
    startDate?: string,
    endDate?: string,
    profileName?: string,
    hoursFilter?: string,
    excludeBacktest?: boolean,
    backtestRunId?: string,
  ) => {
    set({ loading: true, error: null })
    try {
      // If no dates provided, default to today in user's local timezone
      let actualStartDate = startDate
      let actualEndDate = endDate

      if (!startDate && !endDate) {
        // Calculate today's date in user's local timezone
        const today = new Date()
        const year = today.getFullYear()
        const month = String(today.getMonth() + 1).padStart(2, '0')
        const day = String(today.getDate()).padStart(2, '0')
        const todayStr = `${year}-${month}-${day}`

        actualStartDate = todayStr
        actualEndDate = todayStr
      }

      // Set date range for UI display
      const dateRange = startDate && endDate ? { start: startDate, end: endDate } : null
      set({ dateRange })

      // Fetch both trade and level alerts with date parameters
      const limit = dateRange ? 500 : 100
      const [tradeResult, levelResult] = await Promise.all([
        api.getAlerts(
          limit,
          0,
          'trade',
          actualStartDate,
          actualEndDate,
          profileName,
          hoursFilter,
          excludeBacktest,
          backtestRunId,
        ),
        api.getAlerts(limit, 0, 'level', actualStartDate, actualEndDate),
      ])

      // Combine and sort by timestamp (newest first)
      const allAlerts = [...tradeResult.items, ...levelResult.items].sort((a, b) =>
        new Date(b.timestamp).getTime() - new Date(a.timestamp).getTime()
      )

      // Filter out unwanted system alerts
      const filteredAlerts = allAlerts.filter(shouldShowAlert)

      set({ alerts: filteredAlerts, loading: false, sourceFilter: tradeResult.source_filter })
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

      // Cap at 100 to prevent unbounded memory growth — alerts are
      // persisted server-side and re-fetched on page load anyway
      return {
        alerts: [alert, ...state.alerts].slice(0, 100),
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
      isToday(alert.timestamp)
      && alert.confidence != null
      && alert.confidence > 0
    ).length
  },
}))
