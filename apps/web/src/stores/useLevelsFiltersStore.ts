import { create } from 'zustand'
import { persist } from 'zustand/middleware'

interface LevelsFiltersStore {
  // Search text
  searchText: string
  setSearchText: (text: string) => void

  // Source filters
  selectedSources: string[]
  setSelectedSources: (sources: string[]) => void
  toggleSource: (source: string) => void

  // Ticker filters
  selectedTickers: string[]
  setSelectedTickers: (tickers: string[]) => void
  toggleTicker: (ticker: string) => void

  // Zones toggle
  showZones: boolean
  setShowZones: (show: boolean) => void
}

export const useLevelsFiltersStore = create<LevelsFiltersStore>()(
  persist(
    (set) => ({
      searchText: '',
      setSearchText: (text) => set({ searchText: text }),

      selectedSources: ['Key Levels', 'Market Profile', 'VWAP', 'Moving Avg'],
      setSelectedSources: (sources) => set({ selectedSources: sources }),
      toggleSource: (source) =>
        set((state) => {
          if (state.selectedSources.includes(source)) {
            return {
              selectedSources: state.selectedSources.filter((s) => s !== source),
            }
          } else {
            return {
              selectedSources: [...state.selectedSources, source],
            }
          }
        }),

      selectedTickers: ['MES1'],
      setSelectedTickers: (tickers) => set({ selectedTickers: tickers }),
      toggleTicker: (ticker) =>
        set((state) => {
          // Don't allow unchecking all tickers
          if (state.selectedTickers.includes(ticker)) {
            if (state.selectedTickers.length > 1) {
              return {
                selectedTickers: state.selectedTickers.filter((t) => t !== ticker),
              }
            }
            return state
          } else {
            return {
              selectedTickers: [...state.selectedTickers, ticker],
            }
          }
        }),

      showZones: true,
      setShowZones: (show) => set({ showZones: show }),
    }),
    {
      name: 'keryx-levels-filters',
    },
  ),
)
