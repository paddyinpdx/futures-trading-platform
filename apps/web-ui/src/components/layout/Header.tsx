import { ConnectionStatus } from '@/components/common/ConnectionStatus'
import { AudioPlayer } from '@/components/common/AudioPlayer'
import { useSystemStore } from '@/stores/useSystemStore'
import { formatPrice } from '@/lib/utils'

export function Header() {
  const { currentPrice } = useSystemStore()

  return (
    <header className="border-b bg-card">
      <div className="flex h-16 items-center px-6">
        <h1 className="text-2xl font-bold">Keryx Trading Dashboard</h1>
        <div className="ml-auto flex items-center space-x-6">
          {currentPrice && (
            <div className="text-sm">
              <span className="text-muted-foreground">SPX: </span>
              <span className="font-semibold">${formatPrice(currentPrice)}</span>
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
        </div>
      </div>
    </header>
  )
}
