import type { BacktestResult, BacktestRun } from '@/types/backtest'
import { create } from 'zustand'

const getToday = () => {
  const now = new Date()
  const year = now.getFullYear()
  const month = String(now.getMonth() + 1).padStart(2, '0')
  const day = String(now.getDate()).padStart(2, '0')
  return `${year}-${month}-${day}`
}

interface BacktestStore {
  // Cached results
  result: BacktestResult | null
  currentRunId: string | null
  currentRunCompletedAt: string | null
  startDate: string
  endDate: string
  selectedProfile: string

  // Run history for dropdown
  recentRuns: BacktestRun[]

  // UI state
  resultsTab: 'profile' | 'latest' | 'datacheck'
  selectedDay: string // 'all' or 'YYYY-MM-DD'
  configSnapshot: Record<string, unknown> | null

  // Actions
  setResult: (
    result: BacktestResult | null,
    runId?: string | null,
    completedAt?: string | null,
  ) => void
  setDateRange: (start: string, end: string) => void
  setSelectedProfile: (profile: string) => void
  setRecentRuns: (runs: BacktestRun[]) => void
  setResultsTab: (tab: 'profile' | 'latest' | 'datacheck') => void
  setSelectedDay: (day: string) => void
  setConfigSnapshot: (snapshot: Record<string, unknown> | null) => void
  clear: () => void
}

export const useBacktestStore = create<BacktestStore>((set) => ({
  result: null,
  currentRunId: null,
  currentRunCompletedAt: null,
  startDate: getToday(),
  endDate: getToday(),
  selectedProfile: '',

  recentRuns: [],

  resultsTab: 'datacheck',
  selectedDay: 'all',
  configSnapshot: null,

  setResult: (result, runId, completedAt) => {
    set({
      result,
      currentRunId: runId ?? null,
      currentRunCompletedAt: completedAt ?? null,
    })
  },

  setDateRange: (start, end) => {
    set({ startDate: start, endDate: end })
  },

  setSelectedProfile: (profile) => {
    set({ selectedProfile: profile })
  },

  setRecentRuns: (runs) => {
    set({ recentRuns: runs })
  },

  setResultsTab: (tab) => {
    set({ resultsTab: tab })
  },

  setSelectedDay: (day) => {
    set({ selectedDay: day })
  },

  setConfigSnapshot: (snapshot) => {
    set({ configSnapshot: snapshot })
  },

  clear: () => {
    set({
      result: null,
      currentRunId: null,
      currentRunCompletedAt: null,
      startDate: getToday(),
      endDate: getToday(),
      selectedProfile: '',
      recentRuns: [],
      resultsTab: 'datacheck',
      selectedDay: 'all',
      configSnapshot: null,
    })
  },
}))
