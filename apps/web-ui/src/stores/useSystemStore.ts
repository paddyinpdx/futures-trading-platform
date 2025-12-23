import { create } from 'zustand'

type TabType = 'dashboard' | 'trades' | 'alerts' | 'levels' | 'zones' | 'reports' | 'backtest' | 'simulator'

interface Gap {
  ticker: string
  distance: number
  direction: 'up' | 'down'
  fill_price: number
  created_at: string
}

interface SystemStore {
  connected: boolean
  currentPrice: number | null
  priceTimestamp: Date | null
  audioEnabled: boolean
  activeTab: TabType
  mockTimeEnabled: boolean
  mockTime: string | null
  gaps: Gap[]

  setConnected: (connected: boolean) => void
  updatePrice: (ticker: string, price: number) => void
  setAudioEnabled: (enabled: boolean) => void
  setActiveTab: (tab: TabType) => void
  setMockTime: (enabled: boolean, time: string | null) => void
  setGaps: (gaps: Gap[]) => void
}

export const useSystemStore = create<SystemStore>((set) => ({
  connected: false,
  currentPrice: null,
  priceTimestamp: null,
  audioEnabled: true,
  activeTab: 'dashboard',
  mockTimeEnabled: false,
  mockTime: null,
  gaps: [],

  setConnected: (connected) => {
    set({ connected })
  },

  updatePrice: (ticker, price) => {
    // Only track SPX price for now
    if (ticker === 'SPX') {
      set({ currentPrice: price, priceTimestamp: new Date() })
    }
  },

  setAudioEnabled: (enabled) => {
    set({ audioEnabled: enabled })
  },

  setActiveTab: (tab) => {
    set({ activeTab: tab })
  },

  setMockTime: (enabled, time) => {
    set({ mockTimeEnabled: enabled, mockTime: time })
  },

  setGaps: (gaps) => {
    set({ gaps })
  },
}))
