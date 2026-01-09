import { create } from 'zustand'

type TabType = 'dashboard' | 'trades' | 'alerts' | 'levels' | 'zones' | 'gaps' | 'conditions' | 'reports' | 'backtest' | 'simulator' | 'profiles' | 'history'

// Get today's date in YYYY-MM-DD format (local timezone)
const getTodayDate = (): string => {
  const now = new Date()
  const year = now.getFullYear()
  const month = String(now.getMonth() + 1).padStart(2, '0')
  const day = String(now.getDate()).padStart(2, '0')
  return `${year}-${month}-${day}`
}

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
  activeProfileName: string | null
  hasRestrictions: boolean
  globalDate: string  // YYYY-MM-DD format, used by tabs that show historical data

  setConnected: (connected: boolean) => void
  updatePrice: (ticker: string, price: number, openPrice?: number, openPriceTimestamp?: string) => void
  updateTickerPrices: (tickerPrices: { [key: string]: { current: number | null, reference: number | null, reference_type: string } }) => void
  setAudioEnabled: (enabled: boolean) => void
  setActiveTab: (tab: TabType) => void
  setMockTime: (enabled: boolean, time: string | null) => void
  setGaps: (gaps: Gap[]) => void
  setActiveProfile: (name: string | null, hasRestrictions: boolean) => void
  setGlobalDate: (date: string) => void
  resetGlobalDate: () => void
  isGlobalDateToday: () => boolean
}

export const useSystemStore = create<SystemStore>((set, get) => ({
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
  activeProfileName: null,
  hasRestrictions: false,
  globalDate: getTodayDate(),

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

  setActiveProfile: (name, hasRestrictions) => {
    set({ activeProfileName: name, hasRestrictions })
  },

  setGlobalDate: (date) => {
    set({ globalDate: date })
  },

  resetGlobalDate: () => {
    set({ globalDate: getTodayDate() })
  },

  isGlobalDateToday: () => {
    return get().globalDate === getTodayDate()
  },
}))
