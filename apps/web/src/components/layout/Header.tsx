import { api } from '@/api/client'
import { AnnouncementDisplay } from '@/components/common/AnnouncementDisplay'
import { AudioPlayer } from '@/components/common/AudioPlayer'
import { ConnectionStatus } from '@/components/common/ConnectionStatus'
import { SettingsModal } from '@/components/common/SettingsModal'
import { TickerDisplay } from '@/components/layout/TickerDisplay'
import { PnLDisplay } from '@/components/trading/PnLDisplay'
import { usePositionsStore } from '@/stores/usePositionsStore'
import { useSystemStore } from '@/stores/useSystemStore'
import { isFuturesSession } from '@/utils/market'
import { Settings } from 'lucide-react'
import { useEffect, useState } from 'react'

// Format YYYY-MM-DD to readable date
const formatDate = (dateStr: string): string => {
  const [year, month, day] = dateStr.split('-').map(Number)
  const date = new Date(year, month - 1, day)
  return date.toLocaleDateString('en-US', { month: 'short', day: 'numeric' })
}

export function Header() {
  const [settingsOpen, setSettingsOpen] = useState(false)
  const { summary, fetchAll } = usePositionsStore()
  const {
    tickerPrices,
    globalDate,
    isHistoricalMode,
    historicalPnL,
    setHistoricalPnL,
    historicalPoints,
    setHistoricalPoints,
  } = useSystemStore()
  const isHistorical = isHistoricalMode()

  useEffect(() => {
    // Fetch all positions data immediately on mount
    // Real-time updates are now handled by WebSocket positions_snapshot messages
    fetchAll()
  }, [fetchAll])

  // Fetch historical P&L and points when in historical mode
  useEffect(() => {
    if (isHistorical) {
      api.getHistoricalSummary(globalDate)
        .then(data => {
          setHistoricalPnL(data.total_pnl_dollars)
          setHistoricalPoints(data.total_points)
        })
        .catch(() => {
          setHistoricalPnL(null)
          setHistoricalPoints(null)
        })
    }
  }, [isHistorical, globalDate, setHistoricalPnL, setHistoricalPoints])

  // Determine which P&L and points values to show
  const displayPnL = isHistorical ? historicalPnL : summary?.total_pnl_dollars
  const displayPoints = isHistorical ? historicalPoints : summary?.total_points
  const pnlLabel = isHistorical ? `P&L for ${formatDate(globalDate)}` : "Today's P&L"

  return (
    <header className='border-b bg-card'>
      <div className='flex h-24 items-center px-6'>
        <div className='flex items-center'>
          <img
            src='/keryx-logo.png'
            alt='Keryx'
            className='h-20'
          />
        </div>

        {/* Ticker Prices Area - shown during futures session (Sun 15:00 PT – Fri 15:00 PT) */}
        {isFuturesSession() && (
          <div className='ml-6 flex items-center gap-6 border-l pl-6'>
            {tickerPrices['MES'] && (
              <TickerDisplay
                ticker='MES'
                current={tickerPrices['MES'].current}
                reference={tickerPrices['MES'].reference}
                referenceType={tickerPrices['MES'].referenceType}
                timestamp={tickerPrices['MES'].timestamp}
              />
            )}
            {tickerPrices['MNQ'] && (
              <TickerDisplay
                ticker='MNQ'
                current={tickerPrices['MNQ'].current}
                reference={tickerPrices['MNQ'].reference}
                referenceType={tickerPrices['MNQ'].referenceType}
                timestamp={tickerPrices['MNQ'].timestamp}
              />
            )}
          </div>
        )}

        <div className='ml-5'>
          <AnnouncementDisplay />
        </div>
        <div className='ml-auto flex items-center space-x-6'>
          <div className='flex items-center space-x-6'>
            {(summary || displayPnL !== undefined) && (
              <div className='flex flex-col items-center'>
                <span className='text-xs text-muted-foreground'>{pnlLabel}</span>
                <div className='flex items-baseline gap-2 text-lg font-semibold'>
                  <PnLDisplay value={displayPnL ?? 0} type='currency' />
                  {displayPoints !== undefined && displayPoints !== null && (
                    <>
                      <span className='text-muted-foreground font-normal'>/</span>
                      <span className={displayPoints >= 0 ? 'text-success' : 'text-destructive'}>
                        {displayPoints >= 0 ? '+' : ''}
                        {displayPoints.toFixed(2)}
                      </span>
                    </>
                  )}
                </div>
              </div>
            )}
          </div>
          <ConnectionStatus />
          <AudioPlayer />
          <button
            onClick={() => setSettingsOpen(true)}
            className='text-muted-foreground hover:text-foreground transition-colors'
            aria-label='Settings'
          >
            <Settings size={18} />
          </button>
        </div>
      </div>
      <SettingsModal isOpen={settingsOpen} onClose={() => setSettingsOpen(false)} />
    </header>
  )
}
