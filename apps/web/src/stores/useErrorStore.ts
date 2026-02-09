import type { ErrorSeverity } from '@/types/events'
import { create } from 'zustand'

export interface ServerError {
  id?: string // Database ID for API-persisted errors
  message: string
  timestamp: string
  context?: string
  severity?: ErrorSeverity
  error_code?: string
  details?: Record<string, unknown>
  traceback?: string
  count?: number // Number of occurrences when grouped
}

interface ErrorStore {
  errors: ServerError[]
  unreadCount: number
  addError: (error: ServerError) => void
  clearErrors: () => void
  deleteError: (timestamp: string) => void
  getErrorCount: () => number
  markAllRead: () => void
}

export const useErrorStore = create<ErrorStore>((set, get) => ({
  errors: [],
  unreadCount: 0,

  addError: (error) => {
    set((state) => {
      // Deduplicate: find existing error with same message+context+severity
      const existingIndex = state.errors.findIndex(
        (e) =>
          e.message === error.message
          && e.context === error.context
          && e.severity === error.severity,
      )

      if (existingIndex >= 0) {
        // Update existing error: increment count and update timestamp
        const updated = [...state.errors]
        const existing = updated[existingIndex]
        updated[existingIndex] = {
          ...existing,
          count: (existing.count || 1) + (error.count || 1),
          timestamp: error.timestamp, // Use most recent timestamp
          // Update ID if provided (in case existing entry didn't have one)
          id: error.id || existing.id,
        }
        return { errors: updated, unreadCount: state.unreadCount + 1 }
      }

      // New error: add to beginning, cap at 100
      return {
        errors: [error, ...state.errors].slice(0, 100),
        unreadCount: state.unreadCount + 1,
      }
    })
  },

  clearErrors: () => {
    set({ errors: [], unreadCount: 0 })
  },

  deleteError: (timestamp) => {
    set((state) => ({
      errors: state.errors.filter((e) => e.timestamp !== timestamp),
    }))
  },

  getErrorCount: () => {
    return get().errors.length
  },

  markAllRead: () => {
    set({ unreadCount: 0 })
  },
}))
