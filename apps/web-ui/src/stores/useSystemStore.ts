import { create } from 'zustand'

type TabType = 'dashboard' | 'trades' | 'alerts' | 'levels' | 'reports' | 'backtest' | 'simulator'

interface SystemStore {
  connected: boolean
  currentPrice: number | null
  priceTimestamp: Date | null
  audioEnabled: boolean
  activeTab: TabType

  setConnected: (connected: boolean) => void
  updatePrice: (ticker: string, price: number) => void
  setAudioEnabled: (enabled: boolean) => void
  setActiveTab: (tab: TabType) => void
}

export const useSystemStore = create<SystemStore>((set) => ({
  connected: false,
  currentPrice: null,
  priceTimestamp: null,
  audioEnabled: true,
  activeTab: 'dashboard',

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
}))
