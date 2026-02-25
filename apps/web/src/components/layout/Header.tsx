import { api } from '@/api/client'
import { AnnouncementDisplay } from '@/components/common/AnnouncementDisplay'
import { AudioPlayer } from '@/components/common/AudioPlayer'
import { ConnectionStatus } from '@/components/common/ConnectionStatus'
import { SettingsModal } from '@/components/common/SettingsModal'
import { TickerDisplay } from '@/components/layout/TickerDisplay'
import { IBKRExecutionsDialog } from '@/components/trading/IBKRExecutionsDialog'
import { PnLDisplay } from '@/components/trading/PnLDisplay'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { usePositionsStore } from '@/stores/usePositionsStore'
import { useSystemStore } from '@/stores/useSystemStore'
import { AlertTriangle, Settings } from 'lucide-react'
import { useEffect, useState } from 'react'

// Format YYYY-MM-DD to readable date
const formatDate = (dateStr: string): string => {
  const [year, month, day] = dateStr.split('-').map(Number)
  const date = new Date(year, month - 1, day)
  return date.toLocaleDateString('en-US', { month: 'short', day: 'numeric' })
}

// Get today's date in YYYY-MM-DD format (local timezone)
const getTodayDate = (): string => {
  const now = new Date()
  const year = now.getFullYear()
  const month = String(now.getMonth() + 1).padStart(2, '0')
  const day = String(now.getDate()).padStart(2, '0')
  return `${year}-${month}-${day}`
}

export function Header() {
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [showFills, setShowFills] = useState(false)
  const {
    tickerPrices,
    globalDate,
    isHistoricalMode,
  } = useSystemStore()
  const isHistorical = isHistoricalMode()
  // Track trade lifecycle changes to refresh IBKR P&L
  const closedCount = usePositionsStore(s => s.closedPositions.length)
  const openCount = usePositionsStore(s => s.openPositions.length)

  // IBKR FIFO P&L state
  const [ibkrPnl, setIbkrPnl] = useState<number | null>(null)
  const [ibkrPoints, setIbkrPoints] = useState<number | null>(null)
  const [unlinkedFillCount, setUnlinkedFillCount] = useState(0)

  // Fetch IBKR FIFO P&L — always from broker/daily-pnl endpoint
  // Re-fetches when trades open/close (position counts change)
  useEffect(() => {
    const dateParam = globalDate || getTodayDate()
    // TODO: Use active profile ticker instead of hardcoded MES
    api.getBrokerDailyPnl(dateParam, 'MES')
      .then(data => {
        setIbkrPnl(data.net_pnl)
        setIbkrPoints(data.points)
        setUnlinkedFillCount(data.unlinked_fill_count)
      })
      .catch(() => {
        setIbkrPnl(null)
        setIbkrPoints(null)
        setUnlinkedFillCount(0)
      })
  }, [globalDate, closedCount, openCount])

  const pnlLabel = isHistorical && globalDate
    ? `IBKR FIFO P&L for ${formatDate(globalDate)}`
    : 'IBKR FIFO P&L'

  const dateParam = globalDate || getTodayDate()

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

        {/* Ticker Prices Area - shown when backend is sending price data */}
        {(tickerPrices['MES'] || tickerPrices['MNQ']) && (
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
            {ibkrPnl !== null && (
              <div className='flex items-center gap-3'>
                <button
                  onClick={() => setShowFills(true)}
                  className='text-xs px-2.5 py-1 rounded border border-blue-500/30 bg-blue-500/10 text-blue-400 hover:bg-blue-500/20 hover:text-blue-300 transition-colors font-medium mt-[7px]'
                >
                  Fills
                </button>
                <div className='flex flex-col items-center'>
                  <div className='flex items-center gap-1.5'>
                    <span className='text-xs text-muted-foreground'>{pnlLabel}</span>
                    {unlinkedFillCount > 0 && (
                      <TooltipProvider>
                        <Tooltip>
                          <TooltipTrigger asChild>
                            <AlertTriangle className='h-3.5 w-3.5 text-amber-400 cursor-help' />
                          </TooltipTrigger>
                          <TooltipContent
                            side='bottom'
                            className='bg-zinc-700 text-white border-zinc-600 max-w-xs'
                          >
                            <p className='text-xs'>
                              {unlinkedFillCount} fill{unlinkedFillCount !== 1 ? 's' : ''}{' '}
                              not linked to a Keryx trade. Open Fills to inspect, then sync or
                              manually link them.
                            </p>
                          </TooltipContent>
                        </Tooltip>
                      </TooltipProvider>
                    )}
                  </div>
                  <div className='flex items-baseline gap-2 text-lg font-semibold'>
                    <PnLDisplay value={ibkrPnl} type='currency' />
                    {ibkrPoints !== null && (
                      <>
                        <span className='text-muted-foreground font-normal'>/</span>
                        <span className={ibkrPoints >= 0 ? 'text-success' : 'text-destructive'}>
                          {ibkrPoints >= 0 ? '+' : ''}
                          {ibkrPoints.toFixed(2)}
                        </span>
                      </>
                    )}
                  </div>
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
      <IBKRExecutionsDialog
        isOpen={showFills}
        onClose={() => setShowFills(false)}
        date={dateParam}
        ticker='MES'
      />
    </header>
  )
}
