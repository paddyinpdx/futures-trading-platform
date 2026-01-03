import { create } from 'zustand'

type TabType = 'dashboard' | 'trades' | 'alerts' | 'levels' | 'zones' | 'reports' | 'backtest' | 'simulator'

interface Gap {
  ticker: string
  distance: number
  direction: 'up' | 'down'
  fill_price: number
  created_at: string
}

interface TickerPrice {
  current: number | null
  reference: number | null
  referenceType: string
  timestamp: Date | null
}

interface SystemStore {
  connected: boolean
  currentPrice: number | null
  openPrice: number | null
  openPriceTimestamp: Date | null
  priceTimestamp: Date | null
  tickerPrices: { [key: string]: TickerPrice }
  audioEnabled: boolean
  activeTab: TabType
  mockTimeEnabled: boolean
  mockTime: string | null
  gaps: Gap[]
  requireApproval: boolean

  setConnected: (connected: boolean) => void
  updatePrice: (ticker: string, price: number, openPrice?: number, openPriceTimestamp?: string) => void
  updateTickerPrices: (tickerPrices: { [key: string]: { current: number | null, reference: number | null, reference_type: string } }) => void
  setAudioEnabled: (enabled: boolean) => void
  setActiveTab: (tab: TabType) => void
  setMockTime: (enabled: boolean, time: string | null) => void
  setGaps: (gaps: Gap[]) => void
  setRequireApproval: (enabled: boolean) => void
}

export const useSystemStore = create<SystemStore>((set) => ({
  connected: false,
  currentPrice: null,
  openPrice: null,
  openPriceTimestamp: null,
  priceTimestamp: null,
  tickerPrices: {},
  audioEnabled: true,
  activeTab: 'dashboard',
  mockTimeEnabled: false,
  mockTime: null,
  gaps: [],
  requireApproval: false,

  setConnected: (connected) => {
    set({ connected })
  },

  updatePrice: (ticker, price, openPrice, openPriceTimestamp) => {
    const now = new Date()

    // Update legacy SPX tracking (for backward compatibility)
    if (ticker === 'SPX') {
      set((state) => ({
        currentPrice: price,
        priceTimestamp: now,
        // Only update openPrice if provided (happens once per day)
        openPrice: openPrice !== undefined ? openPrice : state.openPrice,
        openPriceTimestamp: openPriceTimestamp !== undefined
          ? new Date(openPriceTimestamp)
          : state.openPriceTimestamp
      }))
    }

    // ALSO update tickerPrices so header reflects real-time WebSocket updates
    set((state) => {
      const existingData = state.tickerPrices[ticker] || { current: null, reference: null, referenceType: '', timestamp: null }

      return {
        tickerPrices: {
          ...state.tickerPrices,
          [ticker]: {
            current: price,
            reference: openPrice !== undefined ? openPrice : existingData.reference,
            referenceType: openPrice !== undefined ? 'open' : existingData.referenceType,
            timestamp: now
          }
        }
      }
    })
  },

  updateTickerPrices: (tickerPrices) => {
    const updatedPrices: { [key: string]: TickerPrice } = {}
    const now = new Date()

    Object.entries(tickerPrices).forEach(([ticker, data]) => {
      updatedPrices[ticker] = {
        current: data.current,
        reference: data.reference,
        referenceType: data.reference_type,
        timestamp: now
      }
    })

    set({ tickerPrices: updatedPrices })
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

  setRequireApproval: (enabled) => {
    set({ requireApproval: enabled })
  },
}))
