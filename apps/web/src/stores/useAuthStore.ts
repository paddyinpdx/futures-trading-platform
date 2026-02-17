import {
  getAccessToken,
  handleCallback,
  hasValidTokens,
  isAuthConfigured,
  login,
  logout,
} from '@/services/auth'
import { create } from 'zustand'

interface AuthStore {
  isAuthenticated: boolean
  isLoading: boolean
  login: () => Promise<void>
  logout: () => void
  handleCallback: (code: string) => Promise<boolean>
  getAccessToken: () => Promise<string | null>
  checkAuth: () => void
}

export const useAuthStore = create<AuthStore>()((set) => ({
  // In dev mode or when auth is not configured, start authenticated
  isAuthenticated: import.meta.env.DEV || !isAuthConfigured(),
  isLoading: false,

  login: async () => {
    await login()
  },

  logout: () => {
    set({ isAuthenticated: false })
    logout()
  },

  handleCallback: async (code: string) => {
    set({ isLoading: true })
    const success = await handleCallback(code)
    set({ isAuthenticated: success, isLoading: false })
    return success
  },

  getAccessToken,

  checkAuth: () => {
    if (import.meta.env.DEV || !isAuthConfigured()) {
      set({ isAuthenticated: true })
      return
    }
    set({ isAuthenticated: hasValidTokens() })
  },
}))
