import { api } from '@/api/client'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { cn } from '@/lib/utils'
import { useSystemStore } from '@/stores/useSystemStore'
import type {
  AlertsHealth,
  DataHealthCheck,
  IBKRHealth,
  IndicatorsHealth,
  WebhookHealth,
} from '@/types/system'
import { useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'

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
  PB_VMVT: 'volatility-momentum-volume-trend',
  PB_LRC: 'linear-regression-channel',
  PB_PIVOT_REVERSAL: 'pivot-reversal',
  PB_SPX_0DTE_REV: 'spx-0dte',
  PB_WEIGHTED_AD: 'weighted-ad',
  PB_TREND_REGIME_CHANGE: 'trend-regime-change',
  PB_WYCKOFF_SPRING_UPTHRUST: 'wyckoff-spring-upthrust',
  PB_QUASIMODO: 'quasimodo',
  PB_PIVOT_TRACKER: 'pivot-tracker',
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

const LEVEL_SOURCE_LABELS: Record<string, string> = {
  KDL: 'Key Daily Levels',
  VPL: 'Volume Profile',
  MA: 'Moving Averages',
  RVW: 'Rolling VWAP',
  '2DVW': '2-Day VWAP',
}

function LevelsHealthTooltip({ health }: { health: AlertsHealth | null }) {
  if (!health) {
    return <p className='text-xs text-blue-200'>No level data yet</p>
  }
  const sources = Object.entries(health.levels ?? {}) as [string, DataHealthCheck][]
  const overlays = Object.entries(health.overlays ?? {}) as [string, DataHealthCheck][]
  return (
    <div className='space-y-2.5'>
      <div className='space-y-1'>
        <div className='text-[10px] font-medium uppercase tracking-wider text-blue-300'>
          Levels Data
        </div>
        {sources.length === 0
          ? <div className='text-xs text-blue-200'>No level sources</div>
          : sources.map(([source, check]) => {
            const missing = check.missing ?? []
            const stale = check.stale ?? []
            const detail = missing.length > 0
              ? `missing ${missing.length}`
              : stale.length > 0
              ? `stale ${stale.length}${check.stale_minutes ? ` · ${check.stale_minutes}m` : ''}`
              : null
            return (
              <div
                key={source}
                className='flex items-center justify-between gap-3 text-xs'
              >
                <div className='flex items-center gap-1.5 min-w-0'>
                  <StatusDot status={check.status} />
                  <span
                    className={check.status === 'ok'
                      ? 'text-blue-200'
                      : check.status === 'warning'
                      ? 'text-warning'
                      : 'text-destructive'}
                  >
                    {LEVEL_SOURCE_LABELS[source] ?? source}
                  </span>
                  {detail && (
                    <span
                      className={check.status === 'error'
                        ? 'text-[10px] text-destructive/80'
                        : 'text-[10px] text-warning/70'}
                    >
                      ({detail})
                    </span>
                  )}
                </div>
                <span className='text-blue-300/50 text-[10px] shrink-0'>
                  {health.position_ticker}
                  {check.expected_cadence ? ` (${check.expected_cadence} TF)` : ''}
                </span>
              </div>
            )
          })}
      </div>
      {overlays.length > 0 && (
        <div className='border-t border-blue-500 pt-2 space-y-1'>
          <div className='text-[10px] font-medium uppercase tracking-wider text-blue-300'>
            Confluence Overlays
          </div>
          {overlays.map(([source, check]) => (
            <div key={source} className='flex items-center justify-between gap-3 text-xs'>
              <div className='flex items-center gap-1.5'>
                <StatusDot status={check.status} />
                <span
                  className={check.status === 'ok'
                    ? 'text-blue-200'
                    : check.status === 'warning'
                    ? 'text-warning'
                    : 'text-destructive'}
                >
                  {check.expected?.[0] ?? source}
                </span>
              </div>
              <span className='text-blue-300/60 text-[10px] shrink-0'>{check.reason ?? '—'}</span>
            </div>
          ))}
        </div>
      )}
      {health.warnings.length > 0 && (
        <div className='border-t border-blue-500 pt-2 space-y-0.5'>
          {health.warnings.map((w, i) => (
            <div key={i} className='text-[10px] text-warning'>{w}</div>
          ))}
        </div>
      )}
    </div>
  )
}

export function ConnectionStatus() {
  const { connected } = useSystemStore()
  const [apiHealthy, setApiHealthy] = useState(true)
  const [ibkrConnected, setIbkrConnected] = useState(false)
  const [ibkrHealth, setIbkrHealth] = useState<IBKRHealth | null>(null)
  const [webhookHealth, setWebhookHealth] = useState<WebhookHealth | null>(null)
  const [indicatorsHealth, setIndicatorsHealth] = useState<IndicatorsHealth | null>(null)
  const [levelsHealth, setLevelsHealth] = useState<AlertsHealth | null>(null)
  const prevConnected = useRef(connected)

  // Dismiss all error toasts when API reconnects
  useEffect(() => {
    if (connected && !prevConnected.current) {
      toast.dismiss()
    }
    prevConnected.current = connected
  }, [connected])

  useEffect(() => {
    let tick = 0
    const checkHealth = async () => {
      // Levels health (3 DB queries) changes at session/minute cadence — fetch it
      // only every 4th tick (~60s) while IBKR/indicator health stays at 15s.
      const refreshLevels = tick % 4 === 0
      tick++
      // Check IBKR health + market status (from /health endpoint)
      try {
        const status = await api.getStatus(true)
        setApiHealthy(true)
        setIbkrConnected(status.ibkr_connected === true)
        setIbkrHealth(status.ibkr ?? null)
        setWebhookHealth(status.webhook ?? null)
      } catch {
        setApiHealthy(false)
        setIbkrConnected(false)
        setIbkrHealth(null)
        setWebhookHealth(null)
      }

      // Alerts Data — indicator heartbeats (not gated on market hours; heartbeats
      // run twice daily including off-hours so we want continuous monitoring).
      try {
        const ih = await api.getIndicatorsHealth(true)
        setIndicatorsHealth(ih)
      } catch {
        setIndicatorsHealth(null)
      }

      // Levels Data — per-source level availability/freshness for the active ticker.
      if (refreshLevels) {
        try {
          const lh = await api.getAlertsQualDataAvailability(true)
          setLevelsHealth(lh)
        } catch {
          setLevelsHealth(null)
        }
      }
    }

    // Check immediately
    checkHealth()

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

      {/* Levels Data — per-source level availability/freshness */}
      <TooltipProvider delayDuration={200}>
        <Tooltip>
          <TooltipTrigger asChild>
            <div className='flex items-center gap-2 cursor-default'>
              <div
                className={cn(
                  'h-2 w-2 rounded-full',
                  !levelsHealth && 'bg-muted',
                  levelsHealth?.overall_status === 'ok' && 'bg-success animate-pulse',
                  levelsHealth?.overall_status === 'warning' && 'bg-warning',
                  levelsHealth?.overall_status === 'degraded' && 'bg-degraded',
                  levelsHealth?.overall_status === 'error' && 'bg-destructive',
                )}
              />
              <span className='text-xs text-muted-foreground'>Levels Data</span>
            </div>
          </TooltipTrigger>
          <TooltipContent
            side='bottom'
            align='end'
            className='w-80 p-3 bg-blue-600 text-white border-blue-700'
          >
            <LevelsHealthTooltip health={levelsHealth} />
          </TooltipContent>
        </Tooltip>
      </TooltipProvider>
    </div>
  )
}
