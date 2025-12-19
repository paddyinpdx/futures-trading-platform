import { create } from 'zustand'

interface SystemStore {
  connected: boolean
  currentPrice: number | null
  priceTimestamp: Date | null
  audioEnabled: boolean

  setConnected: (connected: boolean) => void
  updatePrice: (ticker: string, price: number) => void
  setAudioEnabled: (enabled: boolean) => void
}

export const useSystemStore = create<SystemStore>((set) => ({
  connected: false,
  currentPrice: null,
  priceTimestamp: null,
  audioEnabled: false,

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
}))
