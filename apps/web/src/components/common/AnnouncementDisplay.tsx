import { useEffect } from 'react'
import { useAnnouncementStore } from '@/stores/useAnnouncementStore'

export function AnnouncementDisplay() {
  const { message, setMessage } = useAnnouncementStore()

  useEffect(() => {
    if (message) {
      // Auto-dismiss after 10 seconds
      const timeout = setTimeout(() => {
        setMessage(null)
      }, 10000)

      return () => clearTimeout(timeout)
    }
  }, [message, setMessage])

  if (!message) return null

  return (
    <div className="flex items-center gap-2 px-3 py-1.5 rounded-md bg-blue-500/10 border border-blue-500/30 max-w-md">
      <span className="text-xs text-blue-900 dark:text-blue-100 truncate">
        📢 {message}
      </span>
      <button
        onClick={() => setMessage(null)}
        className="text-blue-700 dark:text-blue-400 hover:text-blue-900 dark:hover:text-blue-200 text-xs flex-shrink-0"
      >
        ✕
      </button>
    </div>
  )
}
