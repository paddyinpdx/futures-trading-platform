import { useState, useEffect } from 'react'
import { RotateCw } from 'lucide-react'
import { useSystemStore } from '@/stores/useSystemStore'
import { Button } from './button'
import { TradingDatePicker } from './TradingDatePicker'

export function GlobalDatePicker() {
  const { globalDate, setGlobalDate, returnToLive, isGlobalDateToday } = useSystemStore()

  // Local state for the picker - only applied when Set is clicked
  const [pendingDate, setPendingDate] = useState(globalDate)

  // Sync pending date when global date changes externally (e.g., Reset button)
  useEffect(() => {
    setPendingDate(globalDate)
  }, [globalDate])

  const isToday = isGlobalDateToday()
  const hasPendingChanges = pendingDate !== globalDate

  // Get today's date for max constraint
  const today = new Date()

  const handleSet = () => {
    if (!pendingDate) return
    setGlobalDate(pendingDate)
  }

  const handleReset = () => {
    returnToLive()
  }

  return (
    <div className="flex items-center gap-2">
      <span className="text-sm text-muted-foreground">Date:</span>
      <TradingDatePicker
        value={pendingDate}
        onChange={setPendingDate}
        maxDate={today}
        className={
          hasPendingChanges
            ? 'bg-yellow-500/20 border-2 border-yellow-500 text-yellow-400 font-medium'
            : isToday
              ? ''
              : 'border-2 border-red-500 text-orange-500 font-medium'
        }
      />
      <Button
        onClick={handleSet}
        size="sm"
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
        size="sm"
        className="px-3 bg-green-600 hover:bg-green-700 text-white"
        disabled={isToday && !hasPendingChanges}
      >
        <RotateCw className="w-3.5 h-3.5 mr-1" />
        Today
      </Button>
    </div>
  )
}
