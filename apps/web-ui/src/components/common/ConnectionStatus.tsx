import { useEffect, useState } from 'react'
import { useSystemStore } from '@/stores/useSystemStore'
import { api } from '@/api/client'
import { cn } from '@/lib/utils'

export function ConnectionStatus() {
  const { connected } = useSystemStore()
  const [schwabConnected, setSchwabConnected] = useState(false)

  useEffect(() => {
    const checkSchwabHealth = async () => {
      try {
        const health = await api.getSchwabHealth()
        setSchwabConnected(health.status === 'healthy' && health.api_connected)
      } catch (error) {
        setSchwabConnected(false)
      }
    }

    // Check immediately
    checkSchwabHealth()

    // Check every 60 seconds
    const interval = setInterval(checkSchwabHealth, 60000)

    return () => clearInterval(interval)
  }, [])

  return (
    <div className="flex items-center gap-4">
      {/* Keryx Connection */}
      <div className="flex items-center gap-2">
        <div
          className={cn(
            'h-2 w-2 rounded-full',
            connected ? 'bg-success animate-pulse' : 'bg-destructive'
          )}
        />
        <span className="text-xs text-muted-foreground">
          Keryx {connected ? 'Connected' : 'Disconnected'}
        </span>
      </div>

      {/* Schwab Connection */}
      <div className="flex items-center gap-2">
        <div
          className={cn(
            'h-2 w-2 rounded-full',
            schwabConnected ? 'bg-success animate-pulse' : 'bg-destructive'
          )}
        />
        <span className="text-xs text-muted-foreground">
          Schwab {schwabConnected ? 'Connected' : 'Disconnected'}
        </span>
      </div>
    </div>
  )
}
