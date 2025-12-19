import { useState } from 'react'
import { Settings } from 'lucide-react'
import { ConnectionStatus } from '@/components/common/ConnectionStatus'
import { AudioPlayer } from '@/components/common/AudioPlayer'
import { AnnouncementDisplay } from '@/components/common/AnnouncementDisplay'
import { SettingsModal } from '@/components/common/SettingsModal'
import { PriceRefreshIndicator } from '@/components/common/PriceRefreshIndicator'
import { ErrorIndicator } from '@/components/common/ErrorIndicator'
import { useSystemStore } from '@/stores/useSystemStore'
import { formatPrice } from '@/lib/utils'

export function Header() {
  const { currentPrice } = useSystemStore()
  const [settingsOpen, setSettingsOpen] = useState(false)

  return (
    <header className="border-b bg-card">
      <div className="flex h-24 items-center pr-6">
        <div className="flex items-center">
          <div className="relative h-24 overflow-hidden" style={{ width: 'auto' }}>
            <img
              src="/keryx-logo.png"
              alt="Keryx"
              className="h-24"
              style={{
                clipPath: 'inset(0 0 0 50%)',
                marginLeft: '-50%',
              }}
            />
          </div>
        </div>
        <div className="ml-5">
          <AnnouncementDisplay />
        </div>
        <div className="ml-auto flex items-center space-x-6">
          {currentPrice && (
            <div className="text-sm flex items-center">
              <span className="text-muted-foreground">SPX: </span>
              <span className="font-semibold">${formatPrice(currentPrice)}</span>
              <PriceRefreshIndicator />
            </div>
          )}
          <ErrorIndicator />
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
