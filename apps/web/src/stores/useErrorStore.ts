import { create } from 'zustand'
import type { ErrorSeverity } from '@/types/events'

export interface ServerError {
  message: string
  timestamp: string
  context?: string
  severity?: ErrorSeverity
  error_code?: string
  details?: Record<string, unknown>
  traceback?: string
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
    set((state) => ({
      errors: [error, ...state.errors],
      unreadCount: state.unreadCount + 1,
    }))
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
