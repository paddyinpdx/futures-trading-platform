import { PriceActionChart } from '@/components/trading/PriceActionChart'
import { Card, CardContent } from '@/components/ui/card'
import { useSystemStore } from '@/stores/useSystemStore'
import type { Position } from '@/types/position'
import {
  addDays,
  getTradingDate,
  snapBackwardToWeekday,
  snapForwardToWeekday,
} from '@/utils/tradingDate'
import { memo, useCallback, useEffect } from 'react'

interface ChartsPanelProps {
  ticker: string
  date: string
  closedTrades: Position[]
  openTrades: Position[]
  carriedOverTrades: Position[]
  backtestRunId?: string
}

export const ChartsPanel = memo(function ChartsPanel({
  ticker,
  date,
  closedTrades,
  openTrades,
  carriedOverTrades,
  backtestRunId,
}: ChartsPanelProps) {
  const setGlobalDate = useSystemStore((s) => s.setGlobalDate)
  const isToday = date === getTradingDate()

  const goBack = useCallback(() => {
    setGlobalDate(snapBackwardToWeekday(addDays(date, -1)))
  }, [date, setGlobalDate])

  const goForward = useCallback(() => {
    if (!isToday) {
      setGlobalDate(snapForwardToWeekday(addDays(date, 1)))
    }
  }, [date, isToday, setGlobalDate])

  // Keyboard navigation: Ctrl+Left / Ctrl+Right
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (!e.ctrlKey && !e.metaKey) return
      if (e.key === 'ArrowLeft') {
        e.preventDefault()
        goBack()
      } else if (e.key === 'ArrowRight' && !isToday) {
        e.preventDefault()
        goForward()
      }
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [goBack, goForward, isToday])

  return (
    <Card>
      <CardContent className='pt-4'>
        <PriceActionChart
          ticker={ticker}
          date={date}
          closedTrades={closedTrades}
          openTrades={openTrades}
          carriedOverTrades={carriedOverTrades}
          backtestRunId={backtestRunId}
          onPrevDay={goBack}
          onNextDay={isToday ? undefined : goForward}
        />
      </CardContent>
    </Card>
  )
})
