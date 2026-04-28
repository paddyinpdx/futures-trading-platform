import { api } from '@/api/client'
import { cn } from '@/lib/utils'
import {
  eachDayOfInterval,
  endOfMonth,
  format,
  isAfter,
  isBefore,
  isWeekend,
  parse,
  startOfMonth,
} from 'date-fns'
import { CalendarIcon } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { Button } from './button'
import { Calendar } from './calendar'
import { Popover, PopoverContent, PopoverTrigger } from './popover'

interface TradingDatePickerProps {
  value: string // YYYY-MM-DD format
  onChange: (date: string) => void
  ticker?: string // Ticker for CME holiday checks (MES/MNQ share same holidays)
  maxDate?: Date
  minDate?: Date
  className?: string
  disabled?: boolean
}

// LocalStorage key for holiday cache
const HOLIDAY_CACHE_KEY = 'keryx-market-holidays-v2'

// Load holiday cache from localStorage
function getHolidayCache(): Map<string, Set<string>> {
  try {
    const stored = localStorage.getItem(HOLIDAY_CACHE_KEY)
    if (stored) {
      const parsed = JSON.parse(stored)
      const map = new Map<string, Set<string>>()
      for (const [key, values] of Object.entries(parsed)) {
        map.set(key, new Set(values as string[]))
      }
      return map
    }
  } catch {
    // Ignore parse errors
  }
  return new Map()
}

// Save holiday cache to localStorage
function saveHolidayCache(cache: Map<string, Set<string>>) {
  try {
    const obj: Record<string, string[]> = {}
    cache.forEach((values, key) => {
      obj[key] = Array.from(values)
    })
    localStorage.setItem(HOLIDAY_CACHE_KEY, JSON.stringify(obj))
  } catch {
    // Ignore storage errors
  }
}

// In-memory cache backed by localStorage
const holidayCache = getHolidayCache()

export function TradingDatePicker({
  value,
  onChange,
  ticker = 'MES',
  maxDate,
  minDate,
  className,
  disabled = false,
}: TradingDatePickerProps) {
  const [open, setOpen] = useState(false)
  const [holidays, setHolidays] = useState<Set<string>>(new Set())
  const [loadingHolidays, setLoadingHolidays] = useState(false)
  const [currentMonth, setCurrentMonth] = useState<Date>(() => {
    if (value) {
      return parse(value, 'yyyy-MM-dd', new Date())
    }
    return new Date()
  })

  // Fetch holidays when month changes or popover opens
  useEffect(() => {
    if (!open) return

    let cancelled = false
    const monthKey = format(currentMonth, 'yyyy-MM')

    const loadHolidays = async () => {
      // Check cache first
      if (holidayCache.has(monthKey)) {
        if (!cancelled) {
          setHolidays(holidayCache.get(monthKey)!)
        }
        return
      }

      setLoadingHolidays(true)

      // Get all weekdays in the month
      const start = startOfMonth(currentMonth)
      const end = endOfMonth(currentMonth)
      const days = eachDayOfInterval({ start, end })
      const weekdays = days.filter(d => !isWeekend(d))

      const holidaySet = new Set<string>()

      await Promise.all(
        weekdays.map(async (day) => {
          const dateStr = format(day, 'yyyy-MM-dd')
          try {
            const result = await api.checkMarketClosed(dateStr, ticker)
            if (result.is_closed) {
              holidaySet.add(dateStr)
            }
          } catch {
            // Ignore errors - treat as open day
          }
        }),
      )

      if (!cancelled) {
        holidayCache.set(monthKey, holidaySet)
        saveHolidayCache(holidayCache)
        setHolidays(holidaySet)
        setLoadingHolidays(false)
      }
    }

    loadHolidays()

    return () => {
      cancelled = true
    }
  }, [currentMonth, open, ticker])

  // Determine if a date should be disabled
  const isDateDisabled = useCallback((date: Date): boolean => {
    // Disable all dates while holidays are loading (prevents race condition)
    if (loadingHolidays) {
      return true
    }

    // Disable weekends. Sunday's Globex session (15:00 PT open) is captured
    // under the *Monday* trading date, so Sat/Sun never identify a valid
    // trading session in the API's session_range_utc model.
    const dow = date.getDay()
    if (dow === 0 || dow === 6) {
      return true
    }

    // Disable dates outside min/max range
    if (maxDate && isAfter(date, maxDate)) {
      return true
    }
    if (minDate && isBefore(date, minDate)) {
      return true
    }

    // Disable holidays
    const dateStr = format(date, 'yyyy-MM-dd')
    if (holidays.has(dateStr)) {
      return true
    }

    return false
  }, [maxDate, minDate, holidays, loadingHolidays])

  const handleSelect = (date: Date | undefined) => {
    // Don't allow selection while loading or if date is disabled
    if (loadingHolidays) return
    if (date && !isDateDisabled(date)) {
      onChange(format(date, 'yyyy-MM-dd'))
      setOpen(false)
    }
  }

  const selectedDate = value ? parse(value, 'yyyy-MM-dd', new Date()) : undefined

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button
          variant='outline'
          disabled={disabled}
          className={cn(
            'w-40 justify-start text-left font-normal',
            !value && 'text-muted-foreground',
            className,
          )}
        >
          <CalendarIcon className='mr-2 h-4 w-4' />
          {value ? format(selectedDate!, 'MM/dd/yyyy') : <span>Pick a date</span>}
        </Button>
      </PopoverTrigger>
      <PopoverContent className='w-auto p-0 bg-zinc-900 border-zinc-700' align='start'>
        {loadingHolidays && (
          <div className='absolute inset-0 bg-zinc-900/80 flex items-center justify-center z-10 rounded-md'>
            <span className='text-sm text-muted-foreground'>Loading...</span>
          </div>
        )}
        <Calendar
          mode='single'
          selected={selectedDate}
          onSelect={handleSelect}
          month={currentMonth}
          onMonthChange={setCurrentMonth}
          disabled={isDateDisabled}
          initialFocus
        />
      </PopoverContent>
    </Popover>
  )
}
