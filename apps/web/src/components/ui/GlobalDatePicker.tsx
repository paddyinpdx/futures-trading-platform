import { useState, useEffect } from 'react'
import { RotateCw } from 'lucide-react'
import { useSystemStore } from '@/stores/useSystemStore'
import { Button } from './button'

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
  const maxDate = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${String(today.getDate()).padStart(2, '0')}`

  const handleSet = () => {
    if (!pendingDate) return
    setGlobalDate(pendingDate)
  }

  const handleReset = () => {
    returnToLive()
    // pendingDate will sync via useEffect
  }

  return (
    <div className="flex items-center gap-2">
      <span className="text-sm text-muted-foreground">Date:</span>
      <input
        type="date"
        value={pendingDate}
        onChange={(e) => setPendingDate(e.target.value)}
        max={maxDate}
        className={`px-3 py-1.5 text-sm rounded-md cursor-pointer w-40 transition-colors ${
          hasPendingChanges
            ? 'bg-yellow-500/20 border-2 border-yellow-500 text-yellow-400 font-medium'
            : isToday
              ? 'bg-card border border-border'
              : 'bg-card border-2 border-red-500 text-orange-500 font-medium'
        }`}
        style={{ colorScheme: 'dark' }}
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
