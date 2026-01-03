import { create } from 'zustand'

export interface ServerError {
  message: string
  timestamp: string
}

interface ErrorStore {
  errors: ServerError[]
  addError: (error: ServerError) => void
  clearErrors: () => void
  getErrorCount: () => number
}

export const useErrorStore = create<ErrorStore>((set, get) => ({
  errors: [],

  addError: (error) => {
    set((state) => ({
      errors: [...state.errors, error]
    }))
  },

  clearErrors: () => {
    set({ errors: [] })
  },

  getErrorCount: () => {
    return get().errors.length
  },
}))
