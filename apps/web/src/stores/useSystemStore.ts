import { api } from '@/api/client'
import type { MarketStatus } from '@/api/types'
import { create } from 'zustand'

type TabType =
  | 'dashboard'
  | 'alerts'
  | 'levels'
  | 'zones'
  | 'gaps'
  | 'backtest'
  | 'profiles'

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

interface HistoricalPrices {
  [ticker: string]: {
    close: number | null
    date: string
  }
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
  gaps: Gap[]
  activeProfileName: string | null
  activeProfileTicker: string | null
  hasRestrictions: boolean
  globalDate: string // YYYY-MM-DD format, used by tabs that show historical data

  // Market status - SINGLE SOURCE OF TRUTH for market open/closed
  marketStatus: MarketStatus | null

  // Historical mode state
  historicalPrices: HistoricalPrices
  historicalPnL: number | null
  historicalPoints: number | null
  backtestProfileName: string | null // Profile used for current backtest context

  setConnected: (connected: boolean) => void
  updatePrice: (
    ticker: string,
    price: number,
    openPrice?: number,
    openPriceTimestamp?: string,
  ) => void
  updateTickerPrices: (
    tickerPrices: {
      [key: string]: { current: number | null; reference: number | null; reference_type: string }
    },
  ) => void
  setAudioEnabled: (enabled: boolean) => void
  setActiveTab: (tab: TabType) => void
  setGaps: (gaps: Gap[]) => void
  setActiveProfile: (name: string | null, hasRestrictions: boolean, ticker?: string | null) => void
  setGlobalDate: (date: string) => void
  resetGlobalDate: () => void
  isGlobalDateToday: () => boolean

  // Market status actions
  fetchMarketStatus: (ticker?: string) => Promise<void>
  isMarketOpen: () => boolean

  // Historical mode actions
  setHistoricalPrices: (prices: HistoricalPrices) => void
  setHistoricalPnL: (pnl: number | null) => void
  setHistoricalPoints: (points: number | null) => void
  setBacktestProfile: (profileName: string | null) => void
  enterHistoricalMode: (date: string, profileName?: string, pnl?: number) => void
  returnToLive: () => void
  isHistoricalMode: () => boolean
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
  gaps: [],
  activeProfileName: null,
  activeProfileTicker: null,
  hasRestrictions: false,
  globalDate: getTodayDate(),

  // Market status - SINGLE SOURCE OF TRUTH
  marketStatus: null,

  // Historical mode state
  historicalPrices: {},
  historicalPnL: null,
  historicalPoints: null,
  backtestProfileName: null,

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
          : state.openPriceTimestamp,
      }))
    }

    // ALSO update tickerPrices so header reflects real-time WebSocket updates
    set((state) => {
      const existingData = state.tickerPrices[ticker]
        || { current: null, reference: null, referenceType: '', timestamp: null }

      return {
        tickerPrices: {
          ...state.tickerPrices,
          [ticker]: {
            current: price,
            reference: openPrice !== undefined ? openPrice : existingData.reference,
            referenceType: openPrice !== undefined ? 'open' : existingData.referenceType,
            timestamp: now,
          },
        },
      }
    })
  },

  updateTickerPrices: (tickerPrices) => {
    const now = new Date()
    const existing = get().tickerPrices

    const merged = { ...existing }
    Object.entries(tickerPrices).forEach(([ticker, data]) => {
      if (data.current != null) {
        merged[ticker] = {
          current: data.current,
          reference: data.reference,
          referenceType: data.reference_type,
          timestamp: now,
        }
      }
    })

    set({ tickerPrices: merged })
  },

  setAudioEnabled: (enabled) => {
    set({ audioEnabled: enabled })
  },

  setActiveTab: (tab) => {
    set({ activeTab: tab })
  },

  setGaps: (gaps) => {
    set({ gaps })
  },

  setActiveProfile: (name, hasRestrictions, ticker) => {
    set({ activeProfileName: name, activeProfileTicker: ticker ?? null, hasRestrictions })
  },

  setGlobalDate: (date) => {
    set({ globalDate: date || getTodayDate(), backtestProfileName: null })
  },

  resetGlobalDate: () => {
    set({ globalDate: getTodayDate() })
  },

  isGlobalDateToday: () => {
    return get().globalDate === getTodayDate()
  },

  // Market status actions - SINGLE SOURCE OF TRUTH
  fetchMarketStatus: async (ticker?: string) => {
    try {
      const effectiveTicker = ticker || get().activeProfileTicker || 'MES'
      const status = await api.getMarketStatus(effectiveTicker)
      set({ marketStatus: status })
    } catch (error) {
      console.error('Failed to fetch market status:', error)
    }
  },

  isMarketOpen: () => {
    return get().marketStatus?.is_open ?? false
  },

  // Historical mode actions
  setHistoricalPrices: (prices) => {
    set({ historicalPrices: prices })
  },

  setHistoricalPnL: (pnl) => {
    set({ historicalPnL: pnl })
  },

  setHistoricalPoints: (points) => {
    set({ historicalPoints: points })
  },

  setBacktestProfile: (profileName) => {
    set({ backtestProfileName: profileName })
  },

  enterHistoricalMode: (date, profileName, pnl) => {
    set({
      globalDate: date || getTodayDate(),
      backtestProfileName: profileName ?? null,
      historicalPrices: {}, // Will be fetched by Header
      historicalPnL: pnl ?? null, // Use provided P&L or fetch later
      historicalPoints: null, // Will be fetched by Header
    })
  },

  returnToLive: () => {
    // Clear pinned run in positions store (dynamic import to avoid circular dep)
    import('./usePositionsStore').then(({ usePositionsStore }) => {
      usePositionsStore.getState().setPinnedRun(null)
    })

    set({
      globalDate: getTodayDate(),
      backtestProfileName: null,
      historicalPrices: {},
      historicalPnL: null,
      historicalPoints: null,
    })
  },

  isHistoricalMode: () => {
    return get().globalDate !== getTodayDate()
  },
}))
