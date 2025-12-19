import { create } from 'zustand'
import { persist } from 'zustand/middleware'

export interface AlertSettings {
  // Alert types
  ema_crossovers: boolean
  vwap: boolean
  momentum: boolean
  pbr_reversals: boolean
  breakouts: boolean
  bounces: boolean

  // Level types
  poc: boolean
  vah_val: boolean
  settlement: boolean
  rth_levels: boolean
  ma_levels: boolean

  // Other
  trade_notifications: boolean
}

interface SettingsStore {
  alertSettings: AlertSettings
  updateAlertSetting: (key: keyof AlertSettings, value: boolean) => void
  resetToDefaults: () => void
}

const defaultSettings: AlertSettings = {
  // Alert types - all enabled by default
  ema_crossovers: true,
  vwap: true,
  momentum: true,
  pbr_reversals: true,
  breakouts: true,
  bounces: true,

  // Level types - all enabled by default
  poc: true,
  vah_val: true,
  settlement: true,
  rth_levels: true,
  ma_levels: true,

  // Other
  trade_notifications: true,
}

export const useSettingsStore = create<SettingsStore>()(
  persist(
    (set) => ({
      alertSettings: defaultSettings,

      updateAlertSetting: (key, value) =>
        set((state) => ({
          alertSettings: { ...state.alertSettings, [key]: value },
        })),

      resetToDefaults: () =>
        set({ alertSettings: defaultSettings }),
    }),
    {
      name: 'keryx-settings',
    }
  )
)
