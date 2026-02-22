import { api } from '@/api/client'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { cn } from '@/lib/utils'
import { useSystemStore } from '@/stores/useSystemStore'
import type { AlertsHealth, DataHealthCheck, IBKRHealth } from '@/types/system'
import { useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'

type DataStatus = 'ok' | 'warning' | 'degraded' | 'error' | 'unknown'

export function StatusDot({ status }: { status: string }) {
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

export function HealthRow({
  label,
  health,
}: {
  label: string
  health: DataHealthCheck
}) {
  const expected = health.expected?.length ?? 0
  const count = health.count ?? 0
  const isFullyAutoCalculated = expected === 0 && (health.auto_calculated?.length ?? 0) > 0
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
        {isFullyAutoCalculated
          ? <span className='text-blue-300'>auto-calculated</span>
          : (
            <>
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
            </>
          )}
      </div>
    </div>
  )
}

function IBKRHealthTooltip({ health }: { health: IBKRHealth | null }) {
  if (!health) {
    return <p className='text-xs text-blue-200'>No IBKR client configured</p>
  }

  const tickers = Object.entries(health.tickers)
  const allHaveData = tickers.length > 0 && tickers.every(([, price]) => price != null)

  return (
    <div className='space-y-2.5'>
      {/* Connection */}
      <div className='space-y-1'>
        <div className='text-[10px] font-medium uppercase tracking-wider text-blue-300'>
          Gateway
        </div>
        <div className='flex items-center justify-between gap-3 text-xs'>
          <div className='flex items-center gap-1.5'>
            <StatusDot status={health.connected ? 'ok' : 'error'} />
            <span className='text-blue-200'>Connection</span>
          </div>
          <span className={health.connected ? 'text-white' : 'text-destructive'}>
            {health.connected ? 'Connected' : 'Disconnected'}
          </span>
        </div>
      </div>

      {/* Market Data */}
      <div className='space-y-1'>
        <div className='text-[10px] font-medium uppercase tracking-wider text-blue-300'>
          Market Data
        </div>
        {tickers.length === 0 ? <div className='text-xs text-blue-200'>No subscriptions</div> : (
          tickers.map(([ticker, price]) => (
            <div key={ticker} className='flex items-center justify-between gap-3 text-xs'>
              <div className='flex items-center gap-1.5'>
                <StatusDot status={price != null ? 'ok' : 'error'} />
                <span className='text-blue-200'>{ticker}</span>
              </div>
              <span className={price != null ? 'text-white' : 'text-destructive'}>
                {price != null
                  ? `$${
                    price.toLocaleString('en-US', {
                      minimumFractionDigits: 2,
                      maximumFractionDigits: 2,
                    })
                  }`
                  : 'No data'}
              </span>
            </div>
          ))
        )}
      </div>

      {/* Position Sync */}
      <div className='space-y-1'>
        <div className='text-[10px] font-medium uppercase tracking-wider text-blue-300'>
          Positions
        </div>
        <div className='flex items-center justify-between gap-3 text-xs'>
          <div className='flex items-center gap-1.5'>
            <StatusDot
              status={health.position_synced == null
                ? 'warning'
                : health.position_synced
                ? 'ok'
                : 'error'}
            />
            <span className='text-blue-200'>Sync</span>
          </div>
          <span
            className={health.position_synced == null
              ? 'text-blue-200'
              : health.position_synced
              ? 'text-white'
              : 'text-destructive'}
          >
            {health.position_synced == null
              ? 'N/A'
              : health.position_synced
              ? 'Synced'
              : 'Mismatch'}
          </span>
        </div>
      </div>

      {/* Overall status hint */}
      {health.connected && !allHaveData && (
        <div className='border-t border-blue-500 pt-2'>
          <div className='text-[10px] text-warning'>
            Connected but missing market data for some tickers
          </div>
        </div>
      )}
    </div>
  )
}

function DataHealthTooltip(
  { health, isMarketOpen, status }: {
    health: AlertsHealth | null
    isMarketOpen: boolean | null
    status: DataStatus
  },
) {
  if (isMarketOpen === false) {
    return <p className='text-xs text-blue-200'>Market closed</p>
  }
  if (!health) {
    return (
      <p className='text-xs text-blue-200'>
        {status === 'error' ? 'Unavailable — check API logs' : 'Loading...'}
      </p>
    )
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
            {check.auto_calculated && check.auto_calculated.length > 0
              && (check.expected?.length ?? 0) > 0 && (
              <div className='ml-4 text-[10px] text-blue-300'>
                auto-calculated: {check.auto_calculated.join(', ')}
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
  const [ibkrHealth, setIbkrHealth] = useState<IBKRHealth | null>(null)
  const [dataStatus, setDataStatus] = useState<DataStatus>('unknown')
  const [dataHealth, setDataHealth] = useState<AlertsHealth | null>(null)
  const [isMarketOpen, setIsMarketOpen] = useState<boolean | null>(null)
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
      // Check IBKR health + market status (from /health endpoint)
      let marketOpen = false
      try {
        const status = await api.getStatus(true)
        setIbkrConnected(status.ibkr_connected === true)
        setIbkrHealth(status.ibkr ?? null)
        marketOpen = status.is_market_open === true
        setIsMarketOpen(marketOpen)
      } catch {
        setIbkrConnected(false)
        setIbkrHealth(null)
        setIsMarketOpen(null)
      }

      // Check qualification data availability (only when market is open)
      if (!marketOpen) {
        setDataStatus('unknown')
        setDataHealth(null)
        return
      }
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
      {/* IBKR Connection */}
      <TooltipProvider delayDuration={200}>
        <Tooltip>
          <TooltipTrigger asChild>
            <div className='flex items-center gap-2 cursor-default'>
              <div
                className={cn(
                  'h-2 w-2 rounded-full',
                  (() => {
                    if (!ibkrConnected) return 'bg-destructive'
                    const prices = Object.values(ibkrHealth?.tickers ?? {})
                    if (prices.length > 0 && prices.every((p) => p != null)) {
                      return 'bg-success animate-pulse'
                    }
                    return 'bg-warning'
                  })(),
                )}
              />
              <span className='text-xs text-muted-foreground'>IBKR</span>
            </div>
          </TooltipTrigger>
          <TooltipContent
            side='bottom'
            align='end'
            className='w-64 p-3 bg-blue-600 text-white border-blue-700'
          >
            <IBKRHealthTooltip health={ibkrHealth} />
          </TooltipContent>
        </Tooltip>
      </TooltipProvider>

      {/* API Connection */}
      <div className='flex items-center gap-2'>
        <div
          className={cn(
            'h-2 w-2 rounded-full',
            connected ? 'bg-success animate-pulse' : 'bg-destructive',
          )}
        />
        <span className='text-xs text-muted-foreground'>Keryx API</span>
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
            <DataHealthTooltip
              health={dataHealth}
              isMarketOpen={isMarketOpen}
              status={dataStatus}
            />
          </TooltipContent>
        </Tooltip>
      </TooltipProvider>
    </div>
  )
}
