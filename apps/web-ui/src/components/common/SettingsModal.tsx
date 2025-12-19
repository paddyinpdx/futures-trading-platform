import { useSettingsStore } from '@/stores/useSettingsStore'
import { X } from 'lucide-react'

interface SettingsModalProps {
  isOpen: boolean
  onClose: () => void
}

export function SettingsModal({ isOpen, onClose }: SettingsModalProps) {
  const { alertSettings, updateAlertSetting, resetToDefaults } = useSettingsStore()

  if (!isOpen) return null

  const settingsGroups = [
    {
      title: 'Alert Types',
      settings: [
        { key: 'ema_crossovers', label: 'EMA Crossovers (Golden/Death Cross)' },
        { key: 'vwap', label: 'VWAP Proximity' },
        { key: 'momentum', label: 'Momentum Signals' },
        { key: 'pbr_reversals', label: 'PBR Reversal Signals' },
        { key: 'breakouts', label: 'Breakouts' },
        { key: 'bounces', label: 'Bounces' },
      ],
    },
    {
      title: 'Level Alerts',
      settings: [
        { key: 'poc', label: 'POC (Point of Control)' },
        { key: 'vah_val', label: 'VAH/VAL (Value Area)' },
        { key: 'settlement', label: 'Settlement' },
        { key: 'rth_levels', label: 'RTH High/Low' },
        { key: 'ma_levels', label: 'Moving Average Levels' },
      ],
    },
    {
      title: 'Other',
      settings: [{ key: 'trade_notifications', label: 'Trade Open/Close Notifications' }],
    },
  ]

  return (
    <>
      {/* Backdrop */}
      <div
        className="fixed inset-0 bg-black/50 z-40"
        onClick={onClose}
      />

      {/* Modal */}
      <div className="fixed right-0 top-0 h-full w-96 bg-card border-l shadow-lg z-50 overflow-y-auto">
        <div className="p-6">
          {/* Header */}
          <div className="flex items-center justify-between mb-6">
            <h2 className="text-xl font-bold">Settings</h2>
            <button
              onClick={onClose}
              className="text-muted-foreground hover:text-foreground"
            >
              <X size={20} />
            </button>
          </div>

          {/* Settings Groups */}
          <div className="space-y-6">
            {settingsGroups.map((group) => (
              <div key={group.title}>
                <h3 className="text-sm font-semibold mb-3 text-muted-foreground">
                  {group.title}
                </h3>
                <div className="space-y-2">
                  {group.settings.map((setting) => (
                    <label
                      key={setting.key}
                      className="flex items-center justify-between py-2 cursor-pointer hover:bg-accent/50 px-2 rounded"
                    >
                      <span className="text-sm">
                        {setting.label}
                      </span>
                      <input
                        type="checkbox"
                        checked={alertSettings[setting.key as keyof typeof alertSettings]}
                        onChange={(e) =>
                          updateAlertSetting(
                            setting.key as keyof typeof alertSettings,
                            e.target.checked
                          )
                        }
                        className="w-4 h-4"
                      />
                    </label>
                  ))}
                </div>
              </div>
            ))}
          </div>

          {/* Reset Button */}
          <button
            onClick={resetToDefaults}
            className="mt-6 w-full py-2 px-4 bg-destructive/10 text-destructive hover:bg-destructive/20 rounded text-sm font-medium"
          >
            Reset to Defaults
          </button>
        </div>
      </div>
    </>
  )
}
