import { useEffect, useState } from 'react'
import { useSystemStore } from '@/stores/useSystemStore'
import { api } from '@/api/client'
import { cn } from '@/lib/utils'

export function ConnectionStatus() {
  const { connected } = useSystemStore()
  const [schwabConnected, setSchwabConnected] = useState(false)
  const [webhookConnected, setWebhookConnected] = useState(false)

  useEffect(() => {
    const checkHealth = async () => {
      // Check Schwab health
      try {
        const health = await api.getSchwabHealth()
        setSchwabConnected(health.status === 'healthy' && health.api_connected)
      } catch {
        setSchwabConnected(false)
      }

      // Check Webhook health
      try {
        const response = await fetch('/webhook-health')
        if (response.ok) {
          const health = await response.json()
          setWebhookConnected(health.status === 'healthy')
        } else {
          setWebhookConnected(false)
        }
      } catch {
        setWebhookConnected(false)
      }
    }

    // Check immediately
    checkHealth()

    // Check every 60 seconds
    const interval = setInterval(checkHealth, 60000)

    return () => clearInterval(interval)
  }, [])

  return (
    <div className="flex items-center gap-4">
      {/* API Connection */}
      <div className="flex items-center gap-2">
        <div
          className={cn(
            'h-2 w-2 rounded-full',
            connected ? 'bg-success animate-pulse' : 'bg-destructive'
          )}
        />
        <span className="text-xs text-muted-foreground">API</span>
      </div>

      {/* Webhook Connection */}
      <div className="flex items-center gap-2">
        <div
          className={cn(
            'h-2 w-2 rounded-full',
            webhookConnected ? 'bg-success animate-pulse' : 'bg-destructive'
          )}
        />
        <span className="text-xs text-muted-foreground">Webhook</span>
      </div>

      {/* Schwab Connection */}
      <div className="flex items-center gap-2">
        <div
          className={cn(
            'h-2 w-2 rounded-full',
            schwabConnected ? 'bg-success animate-pulse' : 'bg-destructive'
          )}
        />
        <span className="text-xs text-muted-foreground">Schwab</span>
      </div>
    </div>
  )
}
