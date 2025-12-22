import { create } from 'zustand'

interface PendingTrade {
  alert_id: string
  alert: {
    ticker: string
    direction: string
    price: number
    confidence: number
  }
  qualified_confidence: number
  qualification_tags: string[]
  reason: string
}

interface PendingTradeStore {
  pendingTrade: PendingTrade | null
  setPendingTrade: (trade: PendingTrade | null) => void
  clearPendingTrade: () => void
}

export const usePendingTradeStore = create<PendingTradeStore>((set) => ({
  pendingTrade: null,
  setPendingTrade: (trade) => set({ pendingTrade: trade }),
  clearPendingTrade: () => set({ pendingTrade: null }),
}))
