import { useCallback, useRef, useState } from 'react'

export type SaveStatus = 'idle' | 'saving' | 'saved' | 'error'

// Auto-persist helper with overlapping-write protection. `saveNow` fires
// immediately; `saveDebounced` coalesces rapid calls (toggles/selects). While a
// PUT is in flight, a newer value is stashed as a single trailing save (latest
// wins — never an unbounded queue) and fired once the current one settles.
export function useAutoSave<T>(persist: (value: T) => Promise<unknown>, debounceMs = 400) {
  const [status, setStatus] = useState<SaveStatus>('idle')
  const persistRef = useRef(persist)
  persistRef.current = persist

  const inFlight = useRef(false)
  const trailing = useRef<{ value: T } | null>(null)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)

  const run = useCallback(async (value: T) => {
    if (inFlight.current) {
      trailing.current = { value }
      return
    }
    inFlight.current = true
    setStatus('saving')
    try {
      await persistRef.current(value)
      setStatus('saved')
    } catch {
      // The api client already surfaces the error toast; keep the local edit.
      setStatus('error')
    } finally {
      inFlight.current = false
      const next = trailing.current
      trailing.current = null
      if (next) void run(next.value)
    }
  }, [])

  const saveNow = useCallback((value: T) => {
    if (timer.current) {
      clearTimeout(timer.current)
      timer.current = null
    }
    void run(value)
  }, [run])

  const saveDebounced = useCallback((value: T) => {
    if (timer.current) clearTimeout(timer.current)
    timer.current = setTimeout(() => {
      timer.current = null
      void run(value)
    }, debounceMs)
  }, [run, debounceMs])

  return { status, saveNow, saveDebounced }
}
