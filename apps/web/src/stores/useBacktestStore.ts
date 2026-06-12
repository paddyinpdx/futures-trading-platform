import type { BacktestResult, BacktestRun, RunSlot } from '@/types/backtest'
import { create } from 'zustand'

const getToday = () => {
  const now = new Date()
  const year = now.getFullYear()
  const month = String(now.getMonth() + 1).padStart(2, '0')
  const day = String(now.getDate()).padStart(2, '0')
  return `${year}-${month}-${day}`
}

function createBaseSlot(): RunSlot {
  return {
    label: 'Base',
    profileName: '',
    settingsOverride: {},
    overrideText: '',
    result: null,
    runId: null,
    completedAt: null,
    status: 'idle',
    error: null,
  }
}

interface BacktestStore {
  // Multi-run slots (index 0 = base, 1+ = variations)
  runs: RunSlot[]

  // Date/profile selection
  startDate: string
  endDate: string
  selectedProfile: string
  alertOrigin: 'backfill' | 'live'
  disallowGatedTradeAlerts: boolean

  // Run history for dropdown
  recentRuns: BacktestRun[]

  // UI state
  resultsTab: string // 'datacheck' | 'run-0' | 'run-1' | ... | 'compare' | 'profile'
  selectedDay: string // 'all' or 'YYYY-MM-DD'
  configSnapshot: Record<string, unknown> | null

  // Actions
  setRunSlot: (index: number, partial: Partial<RunSlot>) => void
  setRuns: (runs: RunSlot[]) => void
  addVariation: () => void
  removeVariation: (index: number) => void

  // Legacy-compatible: set result on base slot (index 0)
  setResult: (
    result: BacktestResult | null,
    runId?: string | null,
    completedAt?: string | null,
  ) => void

  setDateRange: (start: string, end: string) => void
  setSelectedProfile: (profile: string) => void
  setAlertOrigin: (origin: 'backfill' | 'live') => void
  setDisallowGatedTradeAlerts: (v: boolean) => void
  setRecentRuns: (runs: BacktestRun[]) => void
  setResultsTab: (tab: string) => void
  setSelectedDay: (day: string) => void
  setConfigSnapshot: (snapshot: Record<string, unknown> | null) => void
  clear: () => void
}

export const useBacktestStore = create<BacktestStore>((set, get) => ({
  runs: [createBaseSlot()],
  startDate: getToday(),
  endDate: getToday(),
  selectedProfile: '',
  alertOrigin: 'backfill',
  disallowGatedTradeAlerts: true,

  recentRuns: [],

  resultsTab: 'datacheck',
  selectedDay: 'all',
  configSnapshot: null,

  setRunSlot: (index, partial) => {
    set((state) => {
      const runs = [...state.runs]
      if (index >= 0 && index < runs.length) {
        runs[index] = { ...runs[index], ...partial }
      }
      return { runs }
    })
  },

  setRuns: (runs) => {
    set({ runs })
  },

  addVariation: () => {
    const { runs, selectedProfile } = get()
    if (runs.length >= 4) return
    const slot: RunSlot = {
      label: `v${runs.length}`,
      profileName: selectedProfile,
      settingsOverride: {},
      overrideText: '',
      result: null,
      runId: null,
      completedAt: null,
      status: 'idle',
      error: null,
    }
    set({ runs: [...runs, slot] })
  },

  removeVariation: (index) => {
    if (index === 0) return // can't remove base
    set((state) => {
      const runs = state.runs.filter((_, i) => i !== index)
      // Re-label variations
      runs.forEach((r, i) => {
        if (i > 0 && r.label.startsWith('Variation ')) {
          r.label = `Variation ${i}`
        }
      })
      // If we were viewing the removed tab, switch to run-0
      let tab = state.resultsTab
      if (
        tab === `run-${index}`
        || (tab.startsWith('run-') && parseInt(tab.split('-')[1]) >= runs.length)
      ) {
        tab = 'run-0'
      }
      return { runs, resultsTab: tab }
    })
  },

  setResult: (result, runId, completedAt) => {
    set((state) => {
      const runs = [...state.runs]
      runs[0] = {
        ...runs[0],
        result,
        runId: runId ?? null,
        completedAt: completedAt ?? null,
        status: result ? 'done' : 'idle',
        error: null,
      }
      return { runs }
    })
  },

  setDateRange: (start, end) => {
    set({ startDate: start, endDate: end })
  },

  setSelectedProfile: (profile) => {
    set({ selectedProfile: profile })
  },

  setAlertOrigin: (origin) => {
    set({ alertOrigin: origin })
  },

  setDisallowGatedTradeAlerts: (v) => {
    set({ disallowGatedTradeAlerts: v })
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
      runs: [createBaseSlot()],
      startDate: getToday(),
      endDate: getToday(),
      selectedProfile: '',
      alertOrigin: 'backfill',
      disallowGatedTradeAlerts: true,
      recentRuns: [],
      resultsTab: 'datacheck',
      selectedDay: 'all',
      configSnapshot: null,
    })
  },
}))
