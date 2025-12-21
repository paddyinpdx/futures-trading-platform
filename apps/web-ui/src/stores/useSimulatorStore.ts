import { create } from 'zustand'
import type { GapReport } from '@/components/common/DataGapWarning'

export type SimulatorStatus = 'idle' | 'running' | 'paused' | 'stopped'

export interface SimulatorConfig {
  date: string
  speed: number
  startTime: string
  endTime: string
  managementMode: string
  minConfidence: number
  maxOpenTrades: number | null
}

export interface SimulatorProgress {
  currentTime: string
  progress: number
  openTrades: number
  sessionPnl: number
  tradesOpened: number
  tradesClosed: number
}

export interface SimulatorSummary {
  tradesOpened: number
  tradesClosed: number
  winRate: number
  totalPnl: number
  avgPnl: number
  largestWin: number
  largestLoss: number
  durationSimulated: string
}

export interface SimulatorEvent {
  timestamp: string
  type: 'alert' | 'price' | 'level' | 'trade_opened' | 'trade_closed'
  data: any
}

interface SimulatorStore {
  // State
  status: SimulatorStatus
  sessionId: string | null
  config: SimulatorConfig
  progress: SimulatorProgress | null
  summary: SimulatorSummary | null
  gapReport: GapReport | null
  events: SimulatorEvent[]
  error: string | null

  // Actions
  setStatus: (status: SimulatorStatus) => void
  setSessionId: (sessionId: string | null) => void
  setConfig: (config: Partial<SimulatorConfig>) => void
  resetConfig: () => void
  setProgress: (progress: SimulatorProgress) => void
  setSummary: (summary: SimulatorSummary | null) => void
  setGapReport: (report: GapReport | null) => void
  addEvent: (event: SimulatorEvent) => void
  clearEvents: () => void
  setError: (error: string | null) => void
  reset: () => void
}

const defaultConfig: SimulatorConfig = {
  date: new Date().toISOString().split('T')[0],
  speed: 2.0,
  startTime: '06:30',
  endTime: '13:00',
  managementMode: 'runner',
  minConfidence: 75,
  maxOpenTrades: null,
}

export const useSimulatorStore = create<SimulatorStore>((set) => ({
  // Initial state
  status: 'idle',
  sessionId: null,
  config: defaultConfig,
  progress: null,
  summary: null,
  gapReport: null,
  events: [],
  error: null,

  // Actions
  setStatus: (status) => set({ status }),

  setSessionId: (sessionId) => set({ sessionId }),

  setConfig: (configUpdate) =>
    set((state) => ({
      config: { ...state.config, ...configUpdate },
    })),

  resetConfig: () => set({ config: defaultConfig }),

  setProgress: (progress) => set({ progress }),

  setSummary: (summary) => set({ summary }),

  setGapReport: (gapReport) => set({ gapReport }),

  addEvent: (event) =>
    set((state) => ({
      events: [...state.events, event],
    })),

  clearEvents: () => set({ events: [] }),

  setError: (error) => set({ error }),

  reset: () =>
    set({
      status: 'idle',
      sessionId: null,
      progress: null,
      summary: null,
      gapReport: null,
      events: [],
      error: null,
    }),
}))
