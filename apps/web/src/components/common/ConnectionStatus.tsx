import { api } from '@/api/client'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { cn, LEVEL_DISPLAY_NAMES } from '@/lib/utils'
import { useSystemStore } from '@/stores/useSystemStore'
import type { AlertsHealth, IBKRHealth, IndicatorsHealth, WebhookHealth } from '@/types/system'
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

  return (
    <div className='space-y-1.5'>
      {/* Header */}
      <div className='text-xs font-medium'>
        {health.profile} · {health.position_ticker}
      </div>

      {/* Levels - individual rows */}
      <div>
        <div className='text-[10px] font-medium uppercase tracking-wider text-blue-300 mb-0.5'>
          Levels
        </div>
        <div className='space-y-0.5'>
          {Object.entries(health.levels).flatMap(([source, check]) => {
            const items: {
              name: string
              displayName: string
              source: string
              status: string
              detail?: string
            }[] = []
            for (const name of check.expected ?? []) {
              const isMissing = check.missing?.includes(name)
              const isStale = check.stale?.includes(name)
              const staleDetail = isStale
                ? (check.stale_minutes != null && check.stale_minutes > 0
                  ? `${check.stale_minutes}m stale`
                  : 'stale')
                : undefined
              items.push({
                name,
                displayName: LEVEL_DISPLAY_NAMES[name] ?? name,
                source,
                status: isMissing ? 'error' : (isStale ? 'warning' : 'ok'),
                detail: isMissing ? 'missing' : staleDetail,
              })
            }
            for (const name of check.auto_calculated ?? []) {
              items.push({
                name,
                displayName: LEVEL_DISPLAY_NAMES[name] ?? name,
                source: 'auto-calculated',
                status: 'ok',
              })
            }
            return items
          }).map(item => (
            <div key={item.name} className='flex items-center justify-between gap-3 text-xs'>
              <div className='flex items-center gap-1.5 min-w-0'>
                <StatusDot status={item.status} />
                <span
                  className={item.status === 'ok'
                    ? 'text-blue-200'
                    : item.status === 'warning'
                    ? 'text-warning'
                    : 'text-destructive'}
                >
                  {item.displayName}
                </span>
                {item.detail && (
                  <span
                    className={item.status === 'error'
                      ? 'text-[10px] text-destructive/80'
                      : 'text-[10px] text-warning/70'}
                  >
                    ({item.detail})
                  </span>
                )}
              </div>
              <span className='text-blue-300/50 text-[10px] shrink-0'>{item.source}</span>
            </div>
          ))}
        </div>
      </div>

      {/* Zones */}
      <div className='space-y-0.5'>
        <div className='flex items-center justify-between gap-3 text-xs'>
          <div className='flex items-center gap-1.5'>
            <StatusDot status={health.zones.status} />
            <span className='text-blue-200'>Zones</span>
          </div>
          <span className='text-blue-300/50 text-[10px]'>FVG</span>
        </div>
      </div>
    </div>
  )
}

function ApiHealthTooltip(
  { apiHealthy, wsConnected }: { apiHealthy: boolean; wsConnected: boolean },
) {
  return (
    <div className='space-y-2.5'>
      {/* REST API */}
      <div className='space-y-1'>
        <div className='text-[10px] font-medium uppercase tracking-wider text-blue-300'>
          REST API
        </div>
        <div className='flex items-center justify-between gap-3 text-xs'>
          <div className='flex items-center gap-1.5'>
            <StatusDot status={apiHealthy ? 'ok' : 'error'} />
            <span className='text-blue-200'>Status</span>
          </div>
          <span className={apiHealthy ? 'text-white' : 'text-destructive'}>
            {apiHealthy ? 'Connected' : 'Unreachable'}
          </span>
        </div>
      </div>

      {/* WebSocket */}
      <div className='space-y-1'>
        <div className='text-[10px] font-medium uppercase tracking-wider text-blue-300'>
          WebSocket
        </div>
        <div className='flex items-center justify-between gap-3 text-xs'>
          <div className='flex items-center gap-1.5'>
            <StatusDot status={wsConnected ? 'ok' : 'warning'} />
            <span className='text-blue-200'>Status</span>
          </div>
          <span className={wsConnected ? 'text-white' : 'text-warning'}>
            {wsConnected ? 'Connected' : 'Reconnecting'}
          </span>
        </div>
      </div>

      {/* Hint when WS is down but API is up */}
      {!wsConnected && apiHealthy && (
        <div className='border-t border-blue-500 pt-2'>
          <div className='text-[10px] text-warning'>
            Real-time updates paused — reconnecting...
          </div>
        </div>
      )}
    </div>
  )
}

function WebhookHealthTooltip({ health }: { health: WebhookHealth | null }) {
  if (!health) {
    return <p className='text-xs text-blue-200'>Loading...</p>
  }

  return (
    <div className='space-y-2.5'>
      {/* Webhook Service */}
      <div className='space-y-1'>
        <div className='text-[10px] font-medium uppercase tracking-wider text-blue-300'>
          Webhook Service
        </div>
        <div className='flex items-center justify-between gap-3 text-xs'>
          <div className='flex items-center gap-1.5'>
            <StatusDot status={health.reachable ? 'ok' : 'error'} />
            <span className='text-blue-200'>Status</span>
          </div>
          <span className={health.reachable ? 'text-white' : 'text-destructive'}>
            {health.reachable ? 'Reachable' : 'Unreachable'}
          </span>
        </div>
      </div>

      {/* Redis */}
      <div className='space-y-1'>
        <div className='text-[10px] font-medium uppercase tracking-wider text-blue-300'>
          Redis
        </div>
        <div className='flex items-center justify-between gap-3 text-xs'>
          <div className='flex items-center gap-1.5'>
            <StatusDot status={health.redis_connected ? 'ok' : 'error'} />
            <span className='text-blue-200'>Status</span>
          </div>
          <span className={health.redis_connected ? 'text-white' : 'text-destructive'}>
            {health.redis_connected ? 'Connected' : 'Disconnected'}
          </span>
        </div>
      </div>

      {/* Hint when webhook is up but Redis is down */}
      {health.reachable && !health.redis_connected && (
        <div className='border-t border-blue-500 pt-2'>
          <div className='text-[10px] text-warning'>
            Webhook is reachable but cannot publish alerts (Redis down)
          </div>
        </div>
      )}
    </div>
  )
}

// Maps the stable indicator id emitted by emit_heartbeat() (e.g. PB_FVG)
// to the .pine filename so the operator can find the source script at a
// glance. Keep in sync with EXPECTED_INDICATORS in constants/indicators.py.
const INDICATOR_FILENAMES: Record<string, string> = {
  PB_NOTEWORTHY_CANDLES: 'noteworthy-candles',
  PB_FVG: 'fvg',
  PB_VPL: 'volume-profile-levels',
  PB_VMVT: 'volatility-momentum-volume-trend',
  PB_LRC: 'linear-regression-channel',
  PB_PIVOT_REVERSAL: 'pivot-reversal',
  PB_DAYTRADER: 'daytrader',
  PB_WEIGHTED_AD: 'weighted-ad',
  PB_TREND_REGIME_CHANGE: 'trend-regime-change',
  PB_WYCKOFF_SPRING_UPTHRUST: 'wyckoff-spring-upthrust',
  PB_QUASIMODO: 'quasimodo',
}

// Pine reports timeframe.period as a raw resolution string ("1", "5",
// "60", "D"). Format it the way the operator reads it on their charts.
function formatTimeframe(tf: string | null): string {
  if (!tf) return '— TF'
  if (/^\d+$/.test(tf)) {
    const n = parseInt(tf, 10)
    if (n < 60) return `${n}m TF`
    if (n % 60 === 0) return `${n / 60}H TF`
    return `${tf}m TF`
  }
  return `${tf} TF`
}

/** Resolve the timeframe to display for an indicator row. Prefer the
 * heartbeat-reported timeframe; fall back to the operator-registered
 * expected TF so never-seen rows still show what *should* be running. */
function resolveDisplayTimeframe(
  tf: string | null,
  expectedTf: string | null,
): string {
  return formatTimeframe(tf ?? expectedTf)
}

function IndicatorsHealthTooltip(
  { health }: { health: IndicatorsHealth | null },
) {
  if (!health) {
    return <p className='text-xs text-blue-200'>No heartbeat data yet</p>
  }
  return (
    <div className='space-y-2.5'>
      <div className='space-y-1'>
        <div className='text-[10px] font-medium uppercase tracking-wider text-blue-300'>
          Indicator Heartbeats
        </div>
        {health.indicators.map((ind) => (
          <div
            key={`${ind.name}-${ind.ticker}`}
            className='flex items-center justify-between gap-3 text-xs'
          >
            <div className='flex items-center gap-1.5 min-w-0'>
              <StatusDot status={ind.status} />
              <span
                className={ind.status === 'ok'
                  ? 'text-blue-200'
                  : ind.status === 'warning'
                  ? 'text-warning'
                  : 'text-destructive'}
              >
                {INDICATOR_FILENAMES[ind.name] ?? ind.name}
              </span>
              {ind.detail && (
                <span
                  className={ind.status === 'error'
                    ? 'text-[10px] text-destructive/80'
                    : 'text-[10px] text-warning/70'}
                >
                  ({ind.detail})
                </span>
              )}
            </div>
            <span className='text-blue-300/50 text-[10px] shrink-0'>
              {ind.ticker !== ind.expected_ticker
                ? (
                  <span className='text-warning'>
                    {ind.ticker}, expected {ind.expected_ticker}
                  </span>
                )
                : ind.ticker} (
              {ind.expected_timeframe && ind.timeframe
                  && ind.timeframe !== ind.expected_timeframe
                ? (
                  <span className='text-warning'>
                    {formatTimeframe(ind.timeframe)}, expected{' '}
                    {formatTimeframe(ind.expected_timeframe)}
                  </span>
                )
                : resolveDisplayTimeframe(ind.timeframe, ind.expected_timeframe)}
              )
            </span>
          </div>
        ))}
      </div>
    </div>
  )
}

export function ConnectionStatus() {
  const { connected } = useSystemStore()
  const [apiHealthy, setApiHealthy] = useState(true)
  const [ibkrConnected, setIbkrConnected] = useState(false)
  const [ibkrHealth, setIbkrHealth] = useState<IBKRHealth | null>(null)
  const [webhookHealth, setWebhookHealth] = useState<WebhookHealth | null>(null)
  const [dataStatus, setDataStatus] = useState<DataStatus>('unknown')
  const [dataHealth, setDataHealth] = useState<AlertsHealth | null>(null)
  const [indicatorsHealth, setIndicatorsHealth] = useState<IndicatorsHealth | null>(null)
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
        setApiHealthy(true)
        setIbkrConnected(status.ibkr_connected === true)
        setIbkrHealth(status.ibkr ?? null)
        setWebhookHealth(status.webhook ?? null)
        marketOpen = status.is_market_open === true
        setIsMarketOpen(marketOpen)
      } catch {
        setApiHealthy(false)
        setIbkrConnected(false)
        setIbkrHealth(null)
        setWebhookHealth(null)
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

      // Alerts Data — indicator heartbeats (not gated on market hours; heartbeats
      // run twice daily including off-hours so we want continuous monitoring).
      try {
        const ih = await api.getIndicatorsHealth(true)
        setIndicatorsHealth(ih)
      } catch {
        setIndicatorsHealth(null)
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
      <TooltipProvider delayDuration={200}>
        <Tooltip>
          <TooltipTrigger asChild>
            <div className='flex items-center gap-2 cursor-default'>
              <div
                className={cn(
                  'h-2 w-2 rounded-full',
                  !apiHealthy && 'bg-destructive',
                  apiHealthy && connected && 'bg-success animate-pulse',
                  apiHealthy && !connected && 'bg-warning',
                )}
              />
              <span className='text-xs text-muted-foreground'>Keryx API</span>
            </div>
          </TooltipTrigger>
          <TooltipContent
            side='bottom'
            align='end'
            className='w-64 p-3 bg-blue-600 text-white border-blue-700'
          >
            <ApiHealthTooltip apiHealthy={apiHealthy} wsConnected={connected} />
          </TooltipContent>
        </Tooltip>
      </TooltipProvider>

      {/* Webhook */}
      <TooltipProvider delayDuration={200}>
        <Tooltip>
          <TooltipTrigger asChild>
            <div className='flex items-center gap-2 cursor-default'>
              <div
                className={cn(
                  'h-2 w-2 rounded-full',
                  (() => {
                    if (!webhookHealth) return 'bg-muted'
                    if (!webhookHealth.reachable) return 'bg-destructive'
                    if (!webhookHealth.redis_connected) return 'bg-warning'
                    return 'bg-success animate-pulse'
                  })(),
                )}
              />
              <span className='text-xs text-muted-foreground'>Webhook</span>
            </div>
          </TooltipTrigger>
          <TooltipContent
            side='bottom'
            align='end'
            className='w-64 p-3 bg-blue-600 text-white border-blue-700'
          >
            <WebhookHealthTooltip health={webhookHealth} />
          </TooltipContent>
        </Tooltip>
      </TooltipProvider>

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

      {/* Alerts Data — indicator heartbeat health */}
      <TooltipProvider delayDuration={200}>
        <Tooltip>
          <TooltipTrigger asChild>
            <div className='flex items-center gap-2 cursor-default'>
              <div
                className={cn(
                  'h-2 w-2 rounded-full',
                  !indicatorsHealth && 'bg-muted',
                  indicatorsHealth?.status === 'ok' && 'bg-success animate-pulse',
                  indicatorsHealth?.status === 'warning' && 'bg-warning',
                  indicatorsHealth?.status === 'error' && 'bg-destructive',
                )}
              />
              <span className='text-xs text-muted-foreground'>Alerts Data</span>
            </div>
          </TooltipTrigger>
          <TooltipContent
            side='bottom'
            align='end'
            className='w-80 p-3 bg-blue-600 text-white border-blue-700'
          >
            <IndicatorsHealthTooltip health={indicatorsHealth} />
          </TooltipContent>
        </Tooltip>
      </TooltipProvider>
    </div>
  )
}
