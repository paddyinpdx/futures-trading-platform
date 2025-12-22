import { create } from 'zustand'
import { persist } from 'zustand/middleware'

interface AlertsFiltersStore {
  // Trade trigger alerts filters
  tradeableSearchText: string
  setTradeableSearchText: (text: string) => void

  // Informational alerts filters
  informationalSearchText: string
  setInformationalSearchText: (text: string) => void

  // Version filter
  selectedVersion: string
  setSelectedVersion: (version: string) => void

  // Confidence filter
  minConfidence: number
  setMinConfidence: (confidence: number) => void

  // Direction filters
  selectedDirections: string[]
  setSelectedDirections: (directions: string[]) => void
  toggleDirection: (direction: string) => void
}

export const useAlertsFiltersStore = create<AlertsFiltersStore>()(
  persist(
    (set) => ({
      tradeableSearchText: '',
      setTradeableSearchText: (text) => set({ tradeableSearchText: text }),

      informationalSearchText: '',
      setInformationalSearchText: (text) => set({ informationalSearchText: text }),

      selectedVersion: 'all',
      setSelectedVersion: (version) => set({ selectedVersion: version }),

      minConfidence: 0,
      setMinConfidence: (confidence) => set({ minConfidence: confidence }),

      selectedDirections: ['bullish', 'bearish'],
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
    }),
    {
      name: 'keryx-alerts-filters',
    }
  )
)
