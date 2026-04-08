import { api } from '@/api/client'
import { usePositionsStore } from '@/stores/usePositionsStore'
import { useSystemStore } from '@/stores/useSystemStore'
import { ChevronLeft, ChevronRight, RotateCw } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'
import { Button } from './button'
import { TradingDatePicker } from './TradingDatePicker'

export function GlobalDatePicker() {
  const { globalDate, setGlobalDate, returnToLive, isGlobalDateToday } = useSystemStore()
  const {
    excludeBacktest,
    setExcludeBacktest,
    backtestRunId,
    setBacktestRunId,
    pinnedRun,
    setPinnedRun,
  } = usePositionsStore()

  // Local state for the picker - only applied when Set is clicked
  const [pendingDate, setPendingDate] = useState(globalDate)

  // Track whether we're currently fetching the latest backtest run
  const fetchingRef = useRef(false)

  // Sync pending date when global date changes externally (e.g., Reset button)
  useEffect(() => {
    setPendingDate(globalDate)
  }, [globalDate])

  // Resolve backtest run when globalDate changes
  useEffect(() => {
    let cancelled = false
    fetchingRef.current = true

    // If a pinned run exists, check if the date is within its range
    if (pinnedRun) {
      fetchingRef.current = false
      if (globalDate >= pinnedRun.dateStart && globalDate <= pinnedRun.dateEnd) {
        // Date is within pinned run's range — use the pinned run directly
        setBacktestRunId(pinnedRun.id)
        setExcludeBacktest(false)
        return
      }
      // Date is outside pinned run's range — clear pin and fall through
      setPinnedRun(null)
      toast.success(
        "Switched to latest backtest run — selected date is outside the pinned run's range",
        { duration: 5000 },
      )
    }

    // No pin (or pin just cleared) — fetch latest run for this date
    const wasInBacktestMode = !excludeBacktest
    api.getLatestBacktestForDate(globalDate).then((result) => {
      if (cancelled) return
      fetchingRef.current = false

      if (result) {
        setBacktestRunId(result.id)
        // Sticky toggle: stay in Backtest mode if already there or navigated from Backtester
        const fromBacktest = useSystemStore.getState().backtestProfileName !== null
        if (fromBacktest || wasInBacktestMode) {
          setExcludeBacktest(false)
        }
      } else {
        setBacktestRunId(null)
        setExcludeBacktest(true)
      }
    }).catch(() => {
      if (cancelled) return
      fetchingRef.current = false
      setBacktestRunId(null)
      setExcludeBacktest(true)
    })

    return () => {
      cancelled = true
    }
    // pinnedRun deliberately excluded — we read it once at effect start
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [globalDate, setBacktestRunId, setExcludeBacktest, setPinnedRun])

  const isToday = isGlobalDateToday()
  const hasPendingChanges = pendingDate !== globalDate

  // After 3 PM PT (session boundary), allow selecting the next trading day
  const now = new Date()
  const ptTime = new Date(now.toLocaleString('en-US', { timeZone: 'America/Los_Angeles' }))
  const isAfterSessionEnd = ptTime.getHours() >= 15
  const maxAllowedDate = new Date(now)
  if (isAfterSessionEnd) {
    maxAllowedDate.setDate(maxAllowedDate.getDate() + 1)
  }

  const handleSet = () => {
    if (!pendingDate) return
    setGlobalDate(pendingDate)
  }

  const handleReset = () => {
    returnToLive()
  }

  const shiftDay = (delta: number) => {
    const d = new Date(globalDate)
    d.setDate(d.getDate() + delta)
    const dateStr = d.toISOString().split('T')[0]
    const maxStr = maxAllowedDate.toISOString().split('T')[0]
    if (dateStr > maxStr) return
    setPendingDate(dateStr)
    setGlobalDate(dateStr)
  }

  const maxStr = maxAllowedDate.toISOString().split('T')[0]

  return (
    <div className='flex items-center gap-2'>
      <span className='text-sm text-muted-foreground'>Date:</span>
      <Button
        onClick={() => shiftDay(-1)}
        size='sm'
        variant='ghost'
        className='px-1'
        title='Previous day'
      >
        <ChevronLeft className='w-4 h-4' />
      </Button>
      <TradingDatePicker
        value={pendingDate}
        onChange={setPendingDate}
        maxDate={maxAllowedDate}
        className={hasPendingChanges
          ? 'bg-yellow-500/20 border-2 border-yellow-500 text-yellow-400 font-medium'
          : isToday
          ? ''
          : 'border-2 border-red-500 text-orange-500 font-medium'}
      />
      <Button
        onClick={() => shiftDay(1)}
        size='sm'
        variant='ghost'
        className='px-1'
        disabled={globalDate >= maxStr}
        title='Next day'
      >
        <ChevronRight className='w-4 h-4' />
      </Button>
      <Button
        onClick={handleSet}
        size='sm'
        className={`px-3 ${
          hasPendingChanges
            ? 'bg-yellow-600 hover:bg-yellow-700 text-white'
            : 'bg-blue-600 hover:bg-blue-700 text-white'
        }`}
        disabled={!hasPendingChanges}
      >
        Set
      </Button>
      <Button
        onClick={handleReset}
        size='sm'
        className='px-3 bg-green-600 hover:bg-green-700 text-white'
        disabled={isToday && !hasPendingChanges}
      >
        <RotateCw className='w-3.5 h-3.5 mr-1' />
        Today
      </Button>

      {/* Actual / Backtest toggle */}
      <div className='flex items-center gap-3 ml-3 pl-3 border-l border-border'>
        <label className='flex items-center gap-1.5 cursor-pointer'>
          <input
            type='radio'
            name='data-source-global'
            checked={excludeBacktest}
            onChange={() => setExcludeBacktest(true)}
            className='accent-emerald-500'
          />
          <span
            className={`text-sm ${
              excludeBacktest ? 'text-foreground font-semibold' : 'text-muted-foreground'
            }`}
          >
            Actual
          </span>
        </label>
        <label
          className={`flex items-center gap-1.5 ${
            backtestRunId ? 'cursor-pointer' : 'cursor-not-allowed opacity-50'
          }`}
          title={!backtestRunId ? 'None for selected date' : undefined}
        >
          <input
            type='radio'
            name='data-source-global'
            checked={!excludeBacktest}
            onChange={() => {
              if (backtestRunId) setExcludeBacktest(false)
            }}
            disabled={!backtestRunId}
            className='accent-purple-500'
          />
          <span
            className={`text-sm ${
              !excludeBacktest ? 'text-foreground font-semibold' : 'text-muted-foreground'
            }`}
          >
            Backtest
          </span>
          {backtestRunId
            ? (
              <span
                className={`text-[10px] font-mono px-1.5 py-0.5 rounded border cursor-pointer transition-colors ${
                  excludeBacktest
                    ? 'bg-purple-500/5 text-purple-400/40 border-purple-500/10'
                    : 'bg-purple-500/10 text-purple-400 border-purple-500/20 hover:text-purple-300'
                }`}
                onClick={(e) => {
                  e.preventDefault()
                  navigator.clipboard.writeText(backtestRunId)
                }}
                title={`Click to copy: ${backtestRunId}`}
              >
                {backtestRunId.substring(0, 8)}
              </span>
            )
            : null}
        </label>
      </div>
    </div>
  )
}
