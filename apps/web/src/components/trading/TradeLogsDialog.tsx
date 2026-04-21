import { api } from '@/api/client'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { formatPrice } from '@/lib/utils'
import { Check, Copy } from 'lucide-react'
import { useCallback, useEffect, useMemo, useState } from 'react'

interface TradeLog {
  id: string
  log: string
  context_time_at: string
  created_at: string
}

interface IBKRExecution {
  id: string
  exec_id: string
  order_id: number
  trade_id: string | null
  ticker: string
  side: string
  quantity: number
  price: number
  avg_price: number
  exchange: string
  commission: number | null
  realized_pnl: number | null
  executed_at: string
}

interface TimelineEntry {
  id: string
  timestamp: string
  message: string
  type: 'log' | 'fill'
}

interface TradeLogsDialogProps {
  isOpen: boolean
  onClose: () => void
  tradeId: string
  ticker: string
  direction: string
  quantity: number
  entryPrice: number
  pnlDollars?: number
}

function formatLogTime(timestamp: string): string {
  const date = new Date(timestamp)
  const month = String(date.getMonth() + 1).padStart(2, '0')
  const day = String(date.getDate()).padStart(2, '0')
  const time = date.toLocaleTimeString('en-US', {
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  })
  return `${month}/${day} ${time}`
}

function getDateKey(timestamp: string): string {
  const date = new Date(timestamp)
  return `${date.getFullYear()}-${date.getMonth()}-${date.getDate()}`
}

/**
 * Log line color rules:
 * - BROKER lines (orders sent to IBKR): white, indented with ↳
 * - Keryx internal actions (corrections, setup): blue (dim) — no indent
 * - Every BROKER line should follow a Keryx action that explains WHY
 * - Log verbs should be past tense (FILLED, not FILL) — saying what happened
 * - Use position terminology (long/short), not alert terminology (bullish/bearish)
 */
function getLogStyle(message: string): string {
  // Strategy — why the trade happened
  if (
    message.startsWith('QUALIFIED:')
    || message.startsWith('PENDING:') || message.startsWith('CIRCUIT BREAKER:')
  ) return 'text-green-400'

  // Fills — actual IBKR executions (merged from fills tab)
  if (
    message.startsWith('FILLED:') || message.startsWith('SCALE-OUT FILLED:')
    || message.startsWith('EXIT FILLED:')
    || message.startsWith('FILL:') || message.startsWith('SCALE-OUT FILL:')
    || message.startsWith('EXIT FILL:')
  ) {
    return 'text-teal-400'
  }

  // Outcome — trade opened
  if (message.startsWith('OPENED:')) return 'text-blue-400'

  // Outcome — trade closed
  if (message.startsWith('CLOSED:') || message.startsWith('Partial exit')) return 'text-purple-400'

  // Warnings — action-requiring events
  if (
    message.startsWith('EXIT TRIGGERED:') || message.startsWith('EXIT RECONCILED:')
    || message.startsWith('PENDING EXPIRED:') || message.startsWith('PENDING INVALIDATED:')
  ) return 'text-yellow-400'

  // Edits — manual modifications
  if (message.startsWith('STOP EDITED:') || message.startsWith('TARGET EDITED:')) {
    return 'text-amber-400'
  }

  // Keryx internal actions — setup details, corrections
  if (
    message.startsWith('TARGET') || message.startsWith('KL TP:')
    || message.startsWith('TIGHTER STOP') || message.startsWith('ENTRY CORRECTED:')
  ) {
    return 'text-blue-400/70'
  }

  // Monitoring — EMA tracking
  if (
    message.startsWith('EMA TRACKING:') || message.startsWith('EMA RECLAIM')
    || message.startsWith('EMA LOST') || message.startsWith('EMA INITIAL')
  ) return 'text-muted-foreground'

  // Execution — broker events (white/gray default)
  return 'text-foreground'
}

/**
 * Causal priority for same-second sorting (lower = earlier).
 *
 * Rules:
 * - Keryx decisions come before the BROKER actions they trigger
 * - BROKER ↳ lines always follow the Keryx action that caused them
 * - Fills (results) come right after the BROKER actions that produced them
 * - Setup details (TARGET) come after fills since they're informational
 * - Numbered items (TARGET 1, TARGET 2) appear in their natural order
 */
function getLogPriority(message: string): number {
  // Strategy — why the trade happened
  if (message.startsWith('QUALIFIED:')) return 0
  if (message.startsWith('PENDING:')) return 1

  // Lifecycle — trade created
  if (message.startsWith('OPENED:')) return 5

  // Exit decisions — user-initiated manual close is the cause, before broker plumbing
  if (message.startsWith('CLOSED: manual')) return 9
  if (message.startsWith('EXIT TRIGGERED:')) return 10
  if (message.startsWith('CIRCUIT BREAKER:')) return 11
  if (message.startsWith('PENDING EXPIRED:') || message.startsWith('PENDING INVALIDATED:')) {
    return 12
  }

  // Broker plumbing — orders placed/cancelled/adjusted
  if (message.startsWith('BROKER ENTRY:')) return 20
  if (message.startsWith('BROKER STOP CANCELLED:')) return 21
  if (message.startsWith('BROKER EXIT:')) return 22
  if (message.startsWith('BROKER STOP:')) return 23

  // Stop adjustments come AFTER fills — they're reactions to fill corrections
  // Check longer prefixes before shorter (BROKER STOP ADJUSTED before BROKER STOP)
  if (message.startsWith('BROKER STOP ADJUSTED:') || message.startsWith('BROKER STOP MODIFIED:')) {
    return 27
  }

  // Fills — results of the broker orders above
  if (message.startsWith('FILLED:') || message.startsWith('FILL:')) return 25
  if (
    message.startsWith('SCALE-OUT FILLED:') || message.startsWith('SCALE-OUT FILL:')
  ) return 25
  if (message.startsWith('EXIT FILLED:') || message.startsWith('EXIT FILL:')) return 25
  if (message.startsWith('ENTRY CORRECTED:')) return 26

  // Trade setup details (resolved at creation, shown after fills)
  if (message.startsWith('TARGET') || message.startsWith('KL TP:')) return 28

  // Manual edits
  if (message.startsWith('STOP EDITED:') || message.startsWith('TARGET EDITED:')) return 40

  // Monitoring
  if (message.startsWith('EMA') || message.startsWith('TIGHTER STOP')) return 50

  // Reconciliation
  if (message.startsWith('EXIT RECONCILED:')) return 60

  // Final outcomes
  if (message.startsWith('Partial exit')) return 70
  if (message.startsWith('CLOSED:')) return 80

  return 99
}

/** Whether a log line is a broker order that should be indented with ↳. */
function isPlumbingLine(message: string): boolean {
  return message.startsWith('BROKER ')
}

const DIRECTION_RE = /\b(bullish|long|bearish|short)\b/gi

function renderLogMessage(message: string, baseClass: string): React.ReactNode {
  const parts = message.split(DIRECTION_RE)
  if (parts.length === 1) return <span className={baseClass}>{message}</span>
  return (
    <span className={baseClass}>
      {parts.map((part, i) => {
        const lower = part.toLowerCase()
        if (lower === 'long' || lower === 'bullish') {
          return <span key={i} className='text-green-400'>{part}</span>
        }
        if (lower === 'short' || lower === 'bearish') {
          return <span key={i} className='text-red-400'>{part}</span>
        }
        return <span key={i}>{part}</span>
      })}
    </span>
  )
}

function formatFillMessage(ex: IBKRExecution, label: string = 'FILLED'): string {
  const side = ex.side === 'BOT' || ex.side === 'BUY' ? 'BOT' : 'SLD'
  const commission = ex.commission != null ? `, commission: $${ex.commission.toFixed(2)}` : ''
  return `${label}: ${side} ${ex.quantity} @ $${
    formatPrice(ex.price)
  } (${ex.exchange}${commission})`
}

export function TradeLogsDialog({
  isOpen,
  onClose,
  tradeId,
  ticker,
  direction,
  quantity,
  entryPrice,
  pnlDollars,
}: TradeLogsDialogProps) {
  const [logs, setLogs] = useState<TradeLog[]>([])
  const [backtestRunId, setBacktestRunId] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [copiedId, setCopiedId] = useState<'trade' | 'backtest' | null>(null)

  // IBKR fills state
  const [executions, setExecutions] = useState<IBKRExecution[]>([])
  const [fillsLoading, setFillsLoading] = useState(false)

  const copyToClipboard = useCallback(async (text: string, type: 'trade' | 'backtest') => {
    try {
      await navigator.clipboard.writeText(text)
      setCopiedId(type)
      setTimeout(() => setCopiedId(null), 2000)
    } catch (err) {
      console.error('Failed to copy:', err)
    }
  }, [])

  // Fetch logs and fills on dialog open
  useEffect(() => {
    if (!isOpen || !tradeId) return

    let cancelled = false

    const fetchLogs = async () => {
      setLoading(true)
      setError(null)
      try {
        const response = await api.getTradeLogs(tradeId)
        if (!cancelled) {
          setLogs(response.logs)
          setBacktestRunId(response.backtest_run_id || null)
        }
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : 'Failed to load logs')
        }
      } finally {
        if (!cancelled) {
          setLoading(false)
        }
      }
    }

    const fetchFills = async () => {
      setFillsLoading(true)
      try {
        const response = await api.getTradeExecutions(tradeId)
        if (!cancelled) {
          setExecutions(response.executions)
        }
      } catch {
        // Fills are supplementary — don't show error for them
        if (!cancelled) {
          setExecutions([])
        }
      } finally {
        if (!cancelled) {
          setFillsLoading(false)
        }
      }
    }

    fetchLogs()
    // Only fetch fills for non-backtest trades (backtest trades have no IBKR fills)
    // We don't know backtestRunId yet, so always fetch — the API returns empty for backtest trades
    fetchFills()

    return () => {
      cancelled = true
    }
  }, [isOpen, tradeId])

  // Merge logs and fills into a single sorted timeline
  const timeline = useMemo<TimelineEntry[]>(() => {
    const entries: TimelineEntry[] = []

    for (const log of logs) {
      entries.push({
        id: log.id,
        timestamp: log.context_time_at,
        message: log.log,
        type: 'log',
      })
    }

    // Classify fills: entry vs partial close vs final exit
    const isEntrySide = (side: string) => {
      const isBuy = side === 'BOT' || side === 'BUY'
      return direction === 'long' || direction === 'bullish' ? isBuy : !isBuy
    }
    const exitFills = executions.filter(ex => !isEntrySide(ex.side))
    const lastExitFillId = exitFills.length > 0 ? exitFills[exitFills.length - 1].id : null

    for (const ex of executions) {
      let label: string
      if (isEntrySide(ex.side)) {
        label = 'FILLED'
      } else if (ex.id === lastExitFillId) {
        label = 'EXIT FILLED'
      } else {
        label = 'SCALE-OUT FILLED'
      }
      entries.push({
        id: ex.id,
        timestamp: ex.executed_at,
        message: formatFillMessage(ex, label),
        type: 'fill',
      })
    }

    // Proximity-based clustering: group consecutive events within 5s of each other,
    // then sort by causal priority within each cluster. This handles clock drift
    // between IBKR (broker timestamps) and the API server (trade log timestamps).
    const CLUSTER_GAP_MS = 5000
    entries.sort((a, b) => new Date(a.timestamp).getTime() - new Date(b.timestamp).getTime())
    const clusterIds = new Map<string, number>()
    let clusterStart = -Infinity
    let clusterId = 0
    for (const entry of entries) {
      const time = new Date(entry.timestamp).getTime()
      if (time - clusterStart > CLUSTER_GAP_MS) {
        clusterStart = time
        clusterId++
      }
      clusterIds.set(entry.id, clusterId)
    }

    entries.sort((a, b) => {
      const aCluster = clusterIds.get(a.id)!
      const bCluster = clusterIds.get(b.id)!
      if (aCluster !== bCluster) return aCluster - bCluster
      const priorityDiff = getLogPriority(a.message) - getLogPriority(b.message)
      if (priorityDiff !== 0) return priorityDiff
      return new Date(a.timestamp).getTime() - new Date(b.timestamp).getTime()
    })

    return entries
  }, [logs, executions])

  // Commission summary
  const totalCommission = useMemo(() => {
    const total = executions.reduce((sum, ex) => sum + (ex.commission ?? 0), 0)
    return total > 0 ? total : null
  }, [executions])

  const isLoading = loading || fillsLoading
  const directionLabel = direction === 'long' ? 'LONG' : 'SHORT'
  const directionColor = direction === 'long' ? 'text-green-500' : 'text-red-500'

  return (
    <Dialog open={isOpen} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className='max-w-2xl max-h-[80vh] overflow-hidden flex flex-col'>
        <DialogHeader>
          <div className='flex items-start justify-between gap-4'>
            <DialogTitle className='flex items-center gap-2 text-base'>
              <span>{ticker}</span>
              <span className='text-muted-foreground'>×{quantity}</span>
              <span className={directionColor}>{directionLabel}</span>
              <span className='text-muted-foreground'>
                @ ${formatPrice(entryPrice)}
              </span>
              {pnlDollars != null && (
                <span className={pnlDollars >= 0 ? 'text-green-500' : 'text-red-500'}>
                  {pnlDollars >= 0 ? '+' : ''}${pnlDollars.toFixed(2)}
                </span>
              )}
            </DialogTitle>
            <div className='flex items-center gap-3 text-xs shrink-0'>
              <button
                onClick={() => copyToClipboard(tradeId, 'trade')}
                className='font-mono text-muted-foreground hover:text-primary flex items-center gap-1 cursor-pointer'
                title='Click to copy full Trade ID'
              >
                {tradeId.substring(0, 8)}
                {copiedId === 'trade'
                  ? <Check className='w-3 h-3 text-green-500' />
                  : <Copy className='w-3 h-3 opacity-50' />}
              </button>
              <div className='flex items-center gap-1 text-muted-foreground/60'>
                <span>BT:</span>
                {backtestRunId
                  ? (
                    <button
                      onClick={() => copyToClipboard(backtestRunId, 'backtest')}
                      className='font-mono hover:text-primary flex items-center gap-1 cursor-pointer'
                      title='Click to copy full Backtest Run ID'
                    >
                      {backtestRunId.substring(0, 8)}
                      {copiedId === 'backtest'
                        ? <Check className='w-3 h-3 text-green-500' />
                        : <Copy className='w-3 h-3 opacity-50' />}
                    </button>
                  )
                  : <span>N/A</span>}
              </div>
            </div>
          </div>
        </DialogHeader>

        <div className='flex-1 overflow-y-auto max-h-[55vh]'>
          {isLoading
            ? (
              <div className='flex items-center justify-center py-8'>
                <span className='text-muted-foreground'>Loading...</span>
              </div>
            )
            : error
            ? (
              <div className='flex items-center justify-center py-8'>
                <span className='text-red-500'>{error}</span>
              </div>
            )
            : timeline.length === 0
            ? (
              <div className='flex items-center justify-center py-8'>
                <span className='text-muted-foreground'>No logs found for this trade</span>
              </div>
            )
            : (
              <div className='space-y-2 font-mono text-sm'>
                {timeline.map((entry, i) => {
                  const prevEntry = i > 0 ? timeline[i - 1] : null
                  const showDayBreak = prevEntry
                    && getDateKey(entry.timestamp) !== getDateKey(prevEntry.timestamp)
                  return (
                    <div key={entry.id}>
                      {showDayBreak && <div className='border-t-2 border-foreground/40 my-2' />}
                      <div className='flex gap-3 py-1 border-b border-border/50'>
                        <span className='text-muted-foreground whitespace-nowrap'>
                          {formatLogTime(entry.timestamp)}
                        </span>
                        {isPlumbingLine(entry.message)
                          ? (
                            <span className='text-muted-foreground/60'>
                              <span className='mr-1'>↳</span>
                              {renderLogMessage(entry.message, getLogStyle(entry.message))}
                            </span>
                          )
                          : renderLogMessage(entry.message, getLogStyle(entry.message))}
                      </div>
                    </div>
                  )
                })}
              </div>
            )}
        </div>

        {totalCommission != null && (
          <div className='text-xs text-muted-foreground pt-2 border-t font-mono'>
            Total commission: ${totalCommission.toFixed(2)}
          </div>
        )}
      </DialogContent>
    </Dialog>
  )
}
