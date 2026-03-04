import { api } from '@/api/client'
import { UploadModal } from '@/components/common/UploadModal'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { cn } from '@/lib/utils'
import { useSystemStore } from '@/stores/useSystemStore'
import { Upload } from 'lucide-react'
import { useEffect, useState } from 'react'

const GAP_DAYS_OPTIONS = [30, 60, 90, 180, 365]

interface Gap {
  id: string
  ticker: string
  distance: number
  direction: string
  fill_price: number
  filled_at: string | null
  created_at: string
}

const getStoredValue = (key: string, defaultValue: number): number => {
  const stored = localStorage.getItem(key)
  return stored ? parseInt(stored, 10) : defaultValue
}

export function Gaps() {
  const { setGlobalDate } = useSystemStore()

  const [gaps, setGaps] = useState<Gap[]>([])
  const [loading, setLoading] = useState(true)
  const [gapDaysBack, setGapDaysBack] = useState(() => getStoredValue('gaps-days-back', 90))
  const [showUpload, setShowUpload] = useState(false)

  // Fetch gaps from API when lookback changes
  useEffect(() => {
    let cancelled = false

    const fetchGaps = async () => {
      try {
        const tickers = ['MES', 'MNQ']
        const results = await Promise.all(
          tickers.map(t => api.getGapHistory(t, gapDaysBack)),
        )
        if (!cancelled) {
          const allGaps = results.flatMap(r => r.items)
          // Sort by date descending
          allGaps.sort((a, b) =>
            new Date(b.created_at).getTime() - new Date(a.created_at).getTime()
          )
          setGaps(allGaps)
          setLoading(false)
        }
      } catch (error) {
        console.error('Failed to fetch gap history:', error)
        if (!cancelled) {
          setGaps([])
          setLoading(false)
        }
      }
    }

    // eslint-disable-next-line react-hooks/set-state-in-effect
    setLoading(true)
    fetchGaps()

    return () => {
      cancelled = true
    }
  }, [gapDaysBack])

  // Persist settings to localStorage
  useEffect(() => {
    localStorage.setItem('gaps-days-back', gapDaysBack.toString())
  }, [gapDaysBack])

  const getTickerStyle = (ticker: string) => {
    switch (ticker) {
      case 'MES':
        return 'bg-cyan-500/20 text-cyan-300 border-cyan-400/40'
      case 'MNQ':
        return 'bg-violet-500/20 text-violet-300 border-violet-400/40'
      case 'SPX':
        return 'bg-amber-500/20 text-amber-300 border-amber-400/40'
      default:
        return 'bg-slate-500/20 text-slate-300 border-slate-500/30'
    }
  }

  // Filter to only unfilled gaps
  const unfilledGaps = gaps.filter((gap) => !gap.filled_at)

  return (
    <div className='space-y-4'>
      {/* Header */}
      <div className='flex items-center justify-between'>
        <h2 className='text-2xl font-bold'>Unfilled Gaps</h2>

        {/* Controls */}
        <div className='flex items-center gap-4'>
          <Button
            variant='outline'
            size='sm'
            onClick={() => setShowUpload(true)}
            title='Upload CSV'
          >
            <Upload className='w-4 h-4' />
          </Button>
          <div className='flex items-center gap-2'>
            <span className='text-sm font-medium text-muted-foreground'>Lookback:</span>
            <select
              value={gapDaysBack}
              onChange={(e) => setGapDaysBack(parseInt(e.target.value, 10))}
              className='px-3 py-1.5 text-sm bg-card border border-border rounded cursor-pointer'
              style={{ colorScheme: 'dark' }}
            >
              {GAP_DAYS_OPTIONS.map((days) => (
                <option key={days} value={days}>
                  {days} days
                </option>
              ))}
            </select>
          </div>
        </div>
      </div>

      {/* Active Gaps Section */}
      <Card>
        <CardContent className='pt-6'>
          <h3 className='text-lg font-semibold mb-4 flex items-center gap-2'>
            <span>Unfilled Gaps</span>
            <span className='text-sm font-normal text-muted-foreground'>
              ({unfilledGaps.length} unfilled)
            </span>
          </h3>
          {loading
            ? (
              <div className='flex items-center justify-center h-24'>
                <p className='text-muted-foreground'>Loading...</p>
              </div>
            )
            : unfilledGaps.length === 0
            ? (
              <div className='flex items-center justify-center h-24'>
                <p className='text-muted-foreground'>
                  No unfilled gaps in the last {gapDaysBack} days
                </p>
              </div>
            )
            : (
              <div className='space-y-2'>
                {unfilledGaps.map((gap) => {
                  const isGapUp = gap.direction === 'up'
                  const borderColor = isGapUp ? 'border-l-green-500' : 'border-l-red-500'
                  const bgColor = isGapUp ? 'bg-green-500/5' : 'bg-red-500/5'
                  const badgeColor = isGapUp
                    ? 'bg-green-500/20 text-green-700 dark:text-green-400 border-green-500/30'
                    : 'bg-red-500/20 text-red-700 dark:text-red-400 border-red-500/30'

                  return (
                    <div
                      key={gap.id}
                      className={cn(
                        'flex items-center gap-3 px-3 py-2.5 bg-card border-l-4 border-y border-r rounded-md text-sm hover:bg-accent transition-all',
                        borderColor,
                        bgColor,
                      )}
                    >
                      {/* DateTime */}
                      <span className='text-xs text-muted-foreground font-mono whitespace-nowrap'>
                        {new Date(gap.created_at).toLocaleDateString('en-US', {
                          month: 'short',
                          day: 'numeric',
                        })} {new Date(gap.created_at).toLocaleTimeString('en-US', {
                          hour: 'numeric',
                          minute: '2-digit',
                        })}
                      </span>

                      {/* Ticker Badge */}
                      <span
                        className={cn(
                          'px-2 py-0.5 rounded-md border text-xs font-bold whitespace-nowrap',
                          getTickerStyle(gap.ticker),
                        )}
                      >
                        {gap.ticker}
                      </span>

                      {/* Type Badge */}
                      <span
                        className={cn(
                          'px-2.5 py-1 rounded-full text-xs font-bold whitespace-nowrap border',
                          badgeColor,
                        )}
                      >
                        Gap {gap.direction.charAt(0).toUpperCase() + gap.direction.slice(1)}
                      </span>

                      {/* Distance */}
                      <span className='flex-1 min-w-0 font-medium'>
                        {gap.distance.toFixed(1)} points
                      </span>

                      {/* Fill Price */}
                      <span className='px-2.5 py-1 rounded-full bg-indigo-500/20 border border-indigo-500/30 text-xs font-mono font-bold whitespace-nowrap text-white'>
                        Fill @ ${gap.fill_price.toFixed(2)}
                      </span>
                    </div>
                  )
                })}
              </div>
            )}
        </CardContent>
      </Card>

      {/* Upload Modal */}
      <UploadModal
        open={showUpload}
        onOpenChange={setShowUpload}
        onSuccess={(dateRange) => {
          // Set the date picker to the start of the uploaded range
          setGlobalDate(dateRange.start)
        }}
      />
    </div>
  )
}
