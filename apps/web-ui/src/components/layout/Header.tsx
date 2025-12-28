import { useState, useEffect } from 'react'
import { Settings, AlertTriangle } from 'lucide-react'
import { ConnectionStatus } from '@/components/common/ConnectionStatus'
import { AudioPlayer } from '@/components/common/AudioPlayer'
import { AnnouncementDisplay } from '@/components/common/AnnouncementDisplay'
import { SettingsModal } from '@/components/common/SettingsModal'
import { ErrorIndicator } from '@/components/common/ErrorIndicator'
import { PnLDisplay } from '@/components/trading/PnLDisplay'
import { TickerDisplay } from '@/components/layout/TickerDisplay'
import { usePositionsStore } from '@/stores/usePositionsStore'
import { useSystemStore } from '@/stores/useSystemStore'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'

export function Header() {
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [priceAge, setPriceAge] = useState(0)
  const { summary, fetchAll } = usePositionsStore()
  const { currentPrice, openPrice, openPriceTimestamp, priceTimestamp, tickerPrices } = useSystemStore()

  useEffect(() => {
    // Fetch all positions data immediately (includes summary and position prices)
    fetchAll()

    // Refresh every 30 seconds for real-time updates across all pages
    const interval = setInterval(() => {
      fetchAll()
    }, 30000)

    return () => clearInterval(interval)
  }, [fetchAll])

  // Update price age every second
  useEffect(() => {
    if (!priceTimestamp) return

    const updateAge = () => {
      const elapsed = Math.floor((new Date().getTime() - priceTimestamp.getTime()) / 1000)
      setPriceAge(elapsed)
    }

    // Initial update
    updateAge()

    // Update every second
    const interval = setInterval(updateAge, 1000)

    return () => clearInterval(interval)
  }, [priceTimestamp])

  // Format price age as friendly duration
  const formatPriceAge = (seconds: number): string => {
    if (seconds < 60) return `${seconds}s ago`
    const minutes = Math.floor(seconds / 60)
    if (minutes < 60) return `${minutes}m ago`
    const hours = Math.floor(minutes / 60)
    const mins = minutes % 60
    return `${hours}h ${mins}m ago`
  }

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

        {/* Ticker Prices Area */}
        <div className="ml-6 flex items-center gap-6 border-l pl-6">
          {tickerPrices['SPX'] && (
            <TickerDisplay
              ticker="SPX"
              current={tickerPrices['SPX'].current}
              reference={tickerPrices['SPX'].reference}
              referenceType={tickerPrices['SPX'].referenceType}
              timestamp={tickerPrices['SPX'].timestamp}
            />
          )}
          {tickerPrices['MES1!'] && (
            <TickerDisplay
              ticker="MES"
              current={tickerPrices['MES1!'].current}
              reference={tickerPrices['MES1!'].reference}
              referenceType={tickerPrices['MES1!'].referenceType}
              timestamp={tickerPrices['MES1!'].timestamp}
            />
          )}
          {tickerPrices['MNQ1!'] && (
            <TickerDisplay
              ticker="MNQ"
              current={tickerPrices['MNQ1!'].current}
              reference={tickerPrices['MNQ1!'].reference}
              referenceType={tickerPrices['MNQ1!'].referenceType}
              timestamp={tickerPrices['MNQ1!'].timestamp}
            />
          )}
        </div>

        <div className="ml-5">
          <AnnouncementDisplay />
        </div>
        <div className="ml-auto flex items-center space-x-6">
          <ErrorIndicator />
          <div className="flex items-center space-x-6">
            {summary && (
              <div className="flex flex-col items-end">
                <span className="text-xs text-muted-foreground">Today's P&L</span>
                <div className="text-lg font-bold">
                  <PnLDisplay value={summary.total_pnl_dollars} type="currency" />
                </div>
              </div>
            )}
          </div>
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
