import { useSystemStore } from '@/stores/useSystemStore'
import { Button } from './button'

export function GlobalDatePicker() {
  const { globalDate, setGlobalDate, resetGlobalDate, isGlobalDateToday } = useSystemStore()

  const isToday = isGlobalDateToday()

  // Get today's date for max constraint
  const today = new Date()
  const maxDate = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${String(today.getDate()).padStart(2, '0')}`

  return (
    <div className="flex items-center gap-2">
      <span className="text-sm text-muted-foreground">Date:</span>
      <input
        type="date"
        value={globalDate}
        onChange={(e) => setGlobalDate(e.target.value)}
        max={maxDate}
        className={`px-3 py-1.5 text-sm rounded-md cursor-pointer w-40 transition-colors ${
          isToday
            ? 'bg-card border border-border'
            : 'bg-card border-2 border-red-500 text-orange-500 font-medium'
        }`}
        style={{ colorScheme: 'dark' }}
      />
      <Button
        onClick={() => setGlobalDate(globalDate)}
        size="sm"
        className="px-3 bg-blue-600 hover:bg-blue-700 text-white"
        disabled={isToday}
      >
        Set
      </Button>
      <Button
        onClick={resetGlobalDate}
        size="sm"
        variant="outline"
        className="px-3"
        disabled={isToday}
      >
        Reset
      </Button>
    </div>
  )
}
