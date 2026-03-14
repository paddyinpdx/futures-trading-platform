import { EquityCurveChart } from '@/components/trading/EquityCurveChart'
import { PriceActionChart } from '@/components/trading/PriceActionChart'
import { Card, CardContent, CardHeader } from '@/components/ui/card'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { useSystemStore } from '@/stores/useSystemStore'
import type { Position } from '@/types/position'
import { memo, useCallback, useEffect, useState } from 'react'

/** Add/subtract days from a YYYY-MM-DD string */
function addDays(dateStr: string, days: number): string {
  const d = new Date(dateStr + 'T12:00:00') // noon to avoid DST edge cases
  d.setDate(d.getDate() + days)
  return d.toISOString().slice(0, 10)
}

function getTodayDate(): string {
  return new Date().toLocaleDateString('en-CA') // YYYY-MM-DD
}

interface ChartsPanelProps {
  ticker: string
  date: string
  closedTrades: Position[]
  openTrades: Position[]
  carriedOverTrades: Position[]
  equityCurve: [number, number][]
  backtestRunId?: string
}

export const ChartsPanel = memo(function ChartsPanel({
  ticker,
  date,
  closedTrades,
  openTrades,
  carriedOverTrades,
  equityCurve,
  backtestRunId,
}: ChartsPanelProps) {
  const [activeTab, setActiveTab] = useState<'price-action' | 'equity-curve'>('price-action')
  const setGlobalDate = useSystemStore((s) => s.setGlobalDate)
  const isToday = date === getTodayDate()

  const goBack = useCallback(() => {
    setGlobalDate(addDays(date, -1))
  }, [date, setGlobalDate])

  const goForward = useCallback(() => {
    if (!isToday) {
      setGlobalDate(addDays(date, 1))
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
      <CardHeader className='pb-2'>
        <Tabs>
          <TabsList>
            <TabsTrigger
              active={activeTab === 'price-action'}
              onClick={() => setActiveTab('price-action')}
            >
              Chart
            </TabsTrigger>
            <TabsTrigger
              active={activeTab === 'equity-curve'}
              onClick={() => setActiveTab('equity-curve')}
            >
              Equity Curve
            </TabsTrigger>
          </TabsList>
        </Tabs>
      </CardHeader>
      <CardContent>
        {activeTab === 'price-action' && (
          <TabsContent>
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
          </TabsContent>
        )}
        {activeTab === 'equity-curve' && (
          <TabsContent>
            <EquityCurveChart equityCurve={equityCurve} embedded />
          </TabsContent>
        )}
      </CardContent>
    </Card>
  )
})
