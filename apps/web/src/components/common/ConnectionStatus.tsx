import { api } from '@/api/client'
import { cn } from '@/lib/utils'
import { useSystemStore } from '@/stores/useSystemStore'
import { useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'

type DataStatus = 'ok' | 'warning' | 'error' | 'unknown'

export function ConnectionStatus() {
  const { connected } = useSystemStore()
  const [schwabConnected, setSchwabConnected] = useState(false)
  const [webhookConnected, setWebhookConnected] = useState(false)
  const [dataStatus, setDataStatus] = useState<DataStatus>('unknown')
  const prevConnected = useRef(connected)

  // Dismiss all error toasts when API reconnects
  useEffect(() => {
    if (connected && !prevConnected.current) {
      toast.dismiss()
    }
    prevConnected.current = connected
  }, [connected])

  useEffect(() => {
    const checkHealth = async () => {
      // Check Schwab health
      try {
        const health = await api.getSchwabHealth(true)
        setSchwabConnected(health.status === 'healthy' && health.api_connected)
      } catch {
        setSchwabConnected(false)
      }

      // Check Webhook health (via tunnel - webhook comes through Cloudflare tunnel)
      try {
        const status = await api.getStatus(true)
        setWebhookConnected(status.tunnel?.healthy === true)
      } catch {
        setWebhookConnected(false)
      }

      // Check qualification data availability
      try {
        const qualData = await api.getAlertsQualDataAvailability(true)
        setDataStatus(qualData.overall_status)
      } catch {
        setDataStatus('error')
      }
    }

    // Check immediately
    checkHealth()

    // Check every 60 seconds
    const interval = setInterval(checkHealth, 60000)

    return () => clearInterval(interval)
  }, [])

  return (
    <div className='flex items-center gap-4'>
      {/* API Connection */}
      <div className='flex items-center gap-2'>
        <div
          className={cn(
            'h-2 w-2 rounded-full',
            connected ? 'bg-success animate-pulse' : 'bg-destructive',
          )}
        />
        <span className='text-xs text-muted-foreground'>API</span>
      </div>

      {/* Webhook Connection */}
      <div className='flex items-center gap-2'>
        <div
          className={cn(
            'h-2 w-2 rounded-full',
            webhookConnected ? 'bg-success animate-pulse' : 'bg-destructive',
          )}
        />
        <span className='text-xs text-muted-foreground'>Webhook</span>
      </div>

      {/* Schwab Connection */}
      <div className='flex items-center gap-2'>
        <div
          className={cn(
            'h-2 w-2 rounded-full',
            schwabConnected ? 'bg-success animate-pulse' : 'bg-destructive',
          )}
        />
        <span className='text-xs text-muted-foreground'>Schwab</span>
      </div>

      {/* Qualification Data Availability */}
      <div className='flex items-center gap-2'>
        <div
          className={cn(
            'h-2 w-2 rounded-full',
            dataStatus === 'ok' && 'bg-success animate-pulse',
            dataStatus === 'warning' && 'bg-warning',
            dataStatus === 'error' && 'bg-destructive',
            dataStatus === 'unknown' && 'bg-muted',
          )}
        />
        <span className='text-xs text-muted-foreground'>Data</span>
      </div>
    </div>
  )
}
