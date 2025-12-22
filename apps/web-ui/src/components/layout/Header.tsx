import { useState, useEffect } from 'react'
import { Settings } from 'lucide-react'
import { ConnectionStatus } from '@/components/common/ConnectionStatus'
import { AudioPlayer } from '@/components/common/AudioPlayer'
import { AnnouncementDisplay } from '@/components/common/AnnouncementDisplay'
import { SettingsModal } from '@/components/common/SettingsModal'
import { ErrorIndicator } from '@/components/common/ErrorIndicator'
import { PnLDisplay } from '@/components/trading/PnLDisplay'
import { usePositionsStore } from '@/stores/usePositionsStore'

export function Header() {
  const [settingsOpen, setSettingsOpen] = useState(false)
  const { summary, fetchAll } = usePositionsStore()

  useEffect(() => {
    // Fetch all positions data immediately (includes summary and position prices)
    fetchAll()

    // Refresh every 30 seconds for real-time updates across all pages
    const interval = setInterval(() => {
      fetchAll()
    }, 30000)

    return () => clearInterval(interval)
  }, [fetchAll])

  return (
    <header className="border-b bg-card">
      <div className="flex h-24 items-center px-6">
        <div className="flex items-center">
          <img
            src="/keryx-logo.png"
            alt="Keryx"
            className="h-20"
          />
        </div>
        <div className="ml-5">
          <AnnouncementDisplay />
        </div>
        <div className="ml-auto flex items-center space-x-6">
          <ErrorIndicator />
          {summary && (
            <div className="flex flex-col items-end">
              <span className="text-xs text-muted-foreground">Today's P&L</span>
              <div className="text-lg font-bold">
                <PnLDisplay value={summary.total_pnl_dollars} type="currency" />
              </div>
            </div>
          )}
          <ConnectionStatus />
          <AudioPlayer />
          <span className="text-sm text-muted-foreground">
            {new Date().toLocaleDateString('en-US', {
              weekday: 'short',
              month: 'short',
              day: 'numeric',
            })}
          </span>
          <button
            onClick={() => setSettingsOpen(true)}
            className="text-muted-foreground hover:text-foreground transition-colors"
            aria-label="Settings"
          >
            <Settings size={18} />
          </button>
        </div>
      </div>
      <SettingsModal isOpen={settingsOpen} onClose={() => setSettingsOpen(false)} />
    </header>
  )
}
