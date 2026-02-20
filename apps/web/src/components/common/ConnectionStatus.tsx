import { api } from '@/api/client'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { cn } from '@/lib/utils'
import { useSystemStore } from '@/stores/useSystemStore'
import type { AlertsHealth, DataHealthCheck } from '@/types/system'
import { useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'

type DataStatus = 'ok' | 'warning' | 'degraded' | 'error' | 'unknown'

function StatusDot({ status }: { status: string }) {
  return (
    <span
      className={cn(
        'inline-block h-1.5 w-1.5 rounded-full shrink-0',
        status === 'ok' && 'bg-success',
        status === 'warning' && 'bg-warning',
        status === 'degraded' && 'bg-degraded',
        status === 'error' && 'bg-destructive',
      )}
    />
  )
}

function HealthRow({
  label,
  health,
}: {
  label: string
  health: DataHealthCheck
}) {
  const expected = health.expected?.length ?? 0
  const count = health.count ?? 0
  const [now] = useState(() => Date.now())
  const minutesAgo = health.last_updated && !health.stale_minutes
    ? Math.round((now - new Date(health.last_updated).getTime()) / 60000)
    : null

  return (
    <div className='flex items-center justify-between gap-3 text-xs'>
      <div className='flex items-center gap-1.5'>
        <StatusDot status={health.status} />
        <span className='text-blue-200'>{label}</span>
      </div>
      <div className='flex items-center gap-1'>
        {expected > 0 && (
          <span className={cn(health.status !== 'ok' ? 'text-warning' : 'text-white')}>
            {count}/{expected}
          </span>
        )}
        {health.stale_minutes != null && (
          <span className='text-blue-200'>{health.stale_minutes}m ago</span>
        )}
        {minutesAgo != null && (
          <span className='text-blue-200'>
            {minutesAgo}m ago
          </span>
        )}
      </div>
    </div>
  )
}

function DataHealthTooltip({ health }: { health: AlertsHealth | null }) {
  if (!health) {
    return <p className='text-xs text-blue-200'>Loading...</p>
  }

  const levelSources = Object.entries(health.levels)
  const hasWarnings = health.warnings.length > 0

  return (
    <div className='space-y-2.5'>
      {/* Header */}
      <div className='text-xs font-medium'>
        {health.profile} · {health.position_ticker}
      </div>

      {/* Levels */}
      <div className='space-y-1'>
        <div className='text-[10px] font-medium uppercase tracking-wider text-blue-300'>
          Levels
        </div>
        {levelSources.map(([source, check]) => (
          <div key={source}>
            <HealthRow label={source} health={check} />
            {check.missing && check.missing.length > 0 && (
              <div className='ml-4 text-[10px] text-blue-300'>
                missing: {check.missing.join(', ')}
              </div>
            )}
          </div>
        ))}
      </div>

      {/* Conditions */}
      <div className='space-y-1'>
        <div className='text-[10px] font-medium uppercase tracking-wider text-blue-300'>
          Conditions
        </div>
        <HealthRow label='COND' health={health.conditions} />
      </div>

      {/* Zones */}
      <div className='space-y-1'>
        <div className='text-[10px] font-medium uppercase tracking-wider text-blue-300'>
          Zones
        </div>
        <div className='flex items-center justify-between gap-3 text-xs'>
          <div className='flex items-center gap-1.5'>
            <StatusDot status={health.zones.status} />
            <span className='text-blue-200'>FVG</span>
          </div>
          <span>
            {health.zones.count ?? 0} nearby / {health.zones.total ?? 0} total
          </span>
        </div>
      </div>

      {/* Warnings */}
      {hasWarnings && (
        <div className='border-t border-blue-500 pt-2 space-y-1'>
          {health.warnings.map((w, i) => (
            <div key={i} className='text-[10px] text-warning'>
              {w}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

export function ConnectionStatus() {
  const { connected } = useSystemStore()
  const [ibkrConnected, setIbkrConnected] = useState(false)
  const [webhookConnected, setWebhookConnected] = useState(false)
  const [dataStatus, setDataStatus] = useState<DataStatus>('unknown')
  const [dataHealth, setDataHealth] = useState<AlertsHealth | null>(null)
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
      // Check IBKR + Webhook health (both from /health endpoint)
      try {
        const status = await api.getStatus(true)
        setWebhookConnected(status.tunnel?.healthy === true)
        setIbkrConnected(status.ibkr_connected === true)
      } catch {
        setWebhookConnected(false)
        setIbkrConnected(false)
      }

      // Check qualification data availability
      try {
        const qualData = await api.getAlertsQualDataAvailability(true)
        setDataStatus(qualData.overall_status)
        setDataHealth(qualData)
      } catch {
        setDataStatus('error')
        setDataHealth(null)
      }
    }

    // Check immediately
    checkHealth()

    // Check every 60 seconds
    const interval = setInterval(checkHealth, 15000)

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

      {/* IBKR Connection */}
      <div className='flex items-center gap-2'>
        <div
          className={cn(
            'h-2 w-2 rounded-full',
            ibkrConnected ? 'bg-success animate-pulse' : 'bg-destructive',
          )}
        />
        <span className='text-xs text-muted-foreground'>IBKR</span>
      </div>

      {/* Qualification Data Availability */}
      <TooltipProvider delayDuration={200}>
        <Tooltip>
          <TooltipTrigger asChild>
            <div className='flex items-center gap-2 cursor-default'>
              <div
                className={cn(
                  'h-2 w-2 rounded-full',
                  dataStatus === 'ok' && 'bg-success animate-pulse',
                  dataStatus === 'warning' && 'bg-warning',
                  dataStatus === 'degraded' && 'bg-degraded',
                  dataStatus === 'error' && 'bg-destructive',
                  dataStatus === 'unknown' && 'bg-muted',
                )}
              />
              <span className='text-xs text-muted-foreground'>Levels Data</span>
            </div>
          </TooltipTrigger>
          <TooltipContent
            side='bottom'
            align='end'
            className='w-72 p-3 bg-blue-600 text-white border-blue-700'
          >
            <DataHealthTooltip health={dataHealth} />
          </TooltipContent>
        </Tooltip>
      </TooltipProvider>
    </div>
  )
}
