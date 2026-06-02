import { create } from 'zustand'
import { persist } from 'zustand/middleware'

type HoursFilter = 'rth' | 'extended' | 'all'

interface AlertsFiltersStore {
  tradeableSearchText: string
  setTradeableSearchText: (text: string) => void

  informationalSearchText: string
  setInformationalSearchText: (text: string) => void

  minConfidence: number
  setMinConfidence: (confidence: number) => void

  selectedDirections: string[]
  setSelectedDirections: (directions: string[]) => void
  toggleDirection: (direction: string) => void

  // Profile filter (empty string = auto-detect from backtest/active profile)
  selectedProfile: string
  setSelectedProfile: (profile: string) => void

  hoursFilter: HoursFilter
  setHoursFilter: (filter: HoursFilter) => void

  showTradeAlertsOnly: boolean
  setShowTradeAlertsOnly: (show: boolean) => void
}

export const useAlertsFiltersStore = create<AlertsFiltersStore>()(
  persist(
    (set) => ({
      tradeableSearchText: '',
      setTradeableSearchText: (text) => set({ tradeableSearchText: text }),

      informationalSearchText: '',
      setInformationalSearchText: (text) => set({ informationalSearchText: text }),

      minConfidence: 0,
      setMinConfidence: (confidence) => set({ minConfidence: confidence }),

      selectedDirections: ['long', 'short'],
      setSelectedDirections: (directions) => set({ selectedDirections: directions }),
      toggleDirection: (direction) =>
        set((state) => {
          if (state.selectedDirections.includes(direction)) {
            return {
              selectedDirections: state.selectedDirections.filter((d) => d !== direction),
            }
          } else {
            return {
              selectedDirections: [...state.selectedDirections, direction],
            }
          }
        }),

      selectedProfile: '',
      setSelectedProfile: (profile) => set({ selectedProfile: profile }),

      hoursFilter: 'all',
      setHoursFilter: (filter) => set({ hoursFilter: filter }),

      showTradeAlertsOnly: true,
      setShowTradeAlertsOnly: (show) => set({ showTradeAlertsOnly: show }),
    }),
    {
      name: 'keryx-alerts-filters',
      // selectedProfile deliberately excluded — always start with auto-detect
      // to avoid stale profile filtering hiding alerts on page load
      partialize: (state) => ({
        tradeableSearchText: state.tradeableSearchText,
        informationalSearchText: state.informationalSearchText,
        minConfidence: state.minConfidence,
        selectedDirections: state.selectedDirections,
        hoursFilter: state.hoursFilter,
        showTradeAlertsOnly: state.showTradeAlertsOnly,
      }),
    },
  ),
)
