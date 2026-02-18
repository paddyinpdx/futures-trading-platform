import { create } from 'zustand'
import { persist } from 'zustand/middleware'

export interface AlertSettings {
  // Trade alert sources (matches profile alert_types)
  rev: boolean
  mac: boolean
  orb: boolean
  fvgrev: boolean
  fvgmo: boolean
  hls: boolean

  // Level alerts (context alerts from TradingView)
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
  // Trade alerts - all enabled by default
  rev: true,
  mac: true,
  orb: true,
  fvgrev: true,
  fvgmo: true,
  hls: true,

  // Level alerts - all enabled by default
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

      resetToDefaults: () => set({ alertSettings: defaultSettings }),
    }),
    {
      name: 'keryx-settings',
      version: 2,
      migrate: () => ({ alertSettings: defaultSettings }),
    },
  ),
)
