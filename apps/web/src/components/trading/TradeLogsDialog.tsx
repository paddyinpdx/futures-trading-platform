import { api } from '@/api/client'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Check, Copy } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'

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

interface TradeLogsDialogProps {
  isOpen: boolean
  onClose: () => void
  tradeId: string
  ticker: string
}

function formatLogTime(timestamp: string): string {
  const date = new Date(timestamp)
  return date.toLocaleTimeString('en-US', {
    hour: 'numeric',
    minute: '2-digit',
    second: '2-digit',
    hour12: true,
  })
}

function getLogStyle(log: string): string {
  if (log.startsWith('QUALIFIED:')) return 'text-green-400'
  if (log.startsWith('OPENED:')) return 'text-blue-400'
  if (log.startsWith('CLOSED:')) return 'text-purple-400'
  if (log.startsWith('EXIT TRIGGERED:')) return 'text-yellow-400'
  if (log.startsWith('BREAKEVEN TRIGGERED:')) return 'text-cyan-400'
  if (log.startsWith('TRAILING ACTIVATED:')) return 'text-orange-400'
  if (log.startsWith('EMA TRACKING:')) return 'text-muted-foreground'
  if (log.startsWith('STOP EDITED:') || log.startsWith('TARGET EDITED:')) return 'text-amber-400'
  return 'text-foreground'
}

export function TradeLogsDialog({ isOpen, onClose, tradeId, ticker }: TradeLogsDialogProps) {
  const [activeTab, setActiveTab] = useState<'logs' | 'fills'>('logs')
  const [logs, setLogs] = useState<TradeLog[]>([])
  const [backtestRunId, setBacktestRunId] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [copiedId, setCopiedId] = useState<'trade' | 'backtest' | null>(null)

  // IBKR fills state
  const [executions, setExecutions] = useState<IBKRExecution[]>([])
  const [fillsLoading, setFillsLoading] = useState(false)
  const [fillsError, setFillsError] = useState<string | null>(null)

  const copyToClipboard = useCallback(async (text: string, type: 'trade' | 'backtest') => {
    try {
      await navigator.clipboard.writeText(text)
      setCopiedId(type)
      setTimeout(() => setCopiedId(null), 2000)
    } catch (err) {
      console.error('Failed to copy:', err)
    }
  }, [])

  // Fetch logs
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

    fetchLogs()

    return () => {
      cancelled = true
    }
  }, [isOpen, tradeId])

  // Fetch IBKR fills when tab switches to fills
  useEffect(() => {
    if (!isOpen || !tradeId || activeTab !== 'fills') return

    let cancelled = false

    const fetchFills = async () => {
      setFillsLoading(true)
      setFillsError(null)
      try {
        const response = await api.getTradeExecutions(tradeId)
        if (!cancelled) {
          setExecutions(response.executions)
        }
      } catch (err) {
        if (!cancelled) {
          setFillsError(err instanceof Error ? err.message : 'Failed to load fills')
        }
      } finally {
        if (!cancelled) {
          setFillsLoading(false)
        }
      }
    }

    fetchFills()

    return () => {
      cancelled = true
    }
  }, [isOpen, tradeId, activeTab])

  // Reset tab when dialog opens
  useEffect(() => {
    if (isOpen) setActiveTab('logs')
  }, [isOpen])

  return (
    <Dialog open={isOpen} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className='max-w-2xl max-h-[80vh] overflow-hidden flex flex-col'>
        <DialogHeader>
          <DialogTitle>Trade Log - {ticker}</DialogTitle>
        </DialogHeader>

        <Tabs>
          <TabsList>
            <TabsTrigger active={activeTab === 'logs'} onClick={() => setActiveTab('logs')}>
              Logs
            </TabsTrigger>
            {!backtestRunId && (
              <TabsTrigger
                active={activeTab === 'fills'}
                onClick={() => setActiveTab('fills')}
              >
                IBKR Fills
              </TabsTrigger>
            )}
          </TabsList>

          {activeTab === 'logs' && (
            <TabsContent>
              <div className='flex-1 overflow-y-auto max-h-[50vh]'>
                {loading
                  ? (
                    <div className='flex items-center justify-center py-8'>
                      <span className='text-muted-foreground'>Loading logs...</span>
                    </div>
                  )
                  : error
                  ? (
                    <div className='flex items-center justify-center py-8'>
                      <span className='text-red-500'>{error}</span>
                    </div>
                  )
                  : logs.length === 0
                  ? (
                    <div className='flex items-center justify-center py-8'>
                      <span className='text-muted-foreground'>No logs found for this trade</span>
                    </div>
                  )
                  : (
                    <div className='space-y-2 font-mono text-sm'>
                      {logs.map((log) => (
                        <div key={log.id} className='flex gap-3 py-1 border-b border-border/50'>
                          <span className='text-muted-foreground whitespace-nowrap'>
                            {formatLogTime(log.context_time_at)}
                          </span>
                          <span className={getLogStyle(log.log)}>{log.log}</span>
                        </div>
                      ))}
                    </div>
                  )}
              </div>
            </TabsContent>
          )}

          {activeTab === 'fills' && (
            <TabsContent>
              <div className='flex-1 overflow-y-auto max-h-[50vh]'>
                {fillsLoading
                  ? (
                    <div className='flex items-center justify-center py-8'>
                      <span className='text-muted-foreground'>Loading fills...</span>
                    </div>
                  )
                  : fillsError
                  ? (
                    <div className='flex items-center justify-center py-8'>
                      <span className='text-red-500'>{fillsError}</span>
                    </div>
                  )
                  : executions.length === 0
                  ? (
                    <div className='flex items-center justify-center py-8'>
                      <span className='text-muted-foreground'>
                        No IBKR fills for this trade
                      </span>
                    </div>
                  )
                  : (
                    <div className='overflow-x-auto'>
                      <table className='w-full text-sm'>
                        <thead>
                          <tr className='border-b text-left text-muted-foreground'>
                            <th className='py-2 pr-3'>Time</th>
                            <th className='py-2 pr-3'>Side</th>
                            <th className='py-2 pr-3 text-right'>Qty</th>
                            <th className='py-2 pr-3 text-right'>Price</th>
                            <th className='py-2 pr-3 text-right'>Avg Price</th>
                            <th className='py-2 pr-3'>Exchange</th>
                            <th className='py-2 pr-3 text-right'>Commission</th>
                            <th className='py-2 text-right'>P&L</th>
                          </tr>
                        </thead>
                        <tbody className='font-mono'>
                          {executions.map((ex) => (
                            <tr key={ex.id} className='border-b border-border/50'>
                              <td className='py-1.5 pr-3 text-muted-foreground whitespace-nowrap'>
                                {formatLogTime(ex.executed_at)}
                              </td>
                              <td
                                className={`py-1.5 pr-3 ${
                                  ex.side === 'BUY' ? 'text-green-400' : 'text-red-400'
                                }`}
                              >
                                {ex.side}
                              </td>
                              <td className='py-1.5 pr-3 text-right'>{ex.quantity}</td>
                              <td className='py-1.5 pr-3 text-right'>{ex.price.toFixed(2)}</td>
                              <td className='py-1.5 pr-3 text-right'>{ex.avg_price.toFixed(2)}</td>
                              <td className='py-1.5 pr-3 text-muted-foreground'>{ex.exchange}</td>
                              <td className='py-1.5 pr-3 text-right'>
                                {ex.commission != null ? `$${ex.commission.toFixed(2)}` : '-'}
                              </td>
                              <td
                                className={`py-1.5 text-right ${
                                  ex.realized_pnl != null
                                    ? ex.realized_pnl >= 0 ? 'text-green-400' : 'text-red-400'
                                    : ''
                                }`}
                              >
                                {ex.realized_pnl != null ? `$${ex.realized_pnl.toFixed(2)}` : '-'}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
              </div>
            </TabsContent>
          )}
        </Tabs>

        <div className='text-xs text-muted-foreground pt-2 border-t space-y-1'>
          <div className='flex items-center gap-2'>
            <span>Trade ID:</span>
            <button
              onClick={() => copyToClipboard(tradeId, 'trade')}
              className='font-mono text-foreground hover:text-primary flex items-center gap-1 cursor-pointer'
              title='Click to copy'
            >
              {tradeId}
              {copiedId === 'trade'
                ? <Check className='w-3 h-3 text-green-500' />
                : <Copy className='w-3 h-3 opacity-50' />}
            </button>
          </div>
          <div className='flex items-center gap-2'>
            <span>Backtest Run ID:</span>
            {backtestRunId
              ? (
                <button
                  onClick={() => copyToClipboard(backtestRunId, 'backtest')}
                  className='font-mono text-foreground hover:text-primary flex items-center gap-1 cursor-pointer'
                  title='Click to copy'
                >
                  {backtestRunId}
                  {copiedId === 'backtest'
                    ? <Check className='w-3 h-3 text-green-500' />
                    : <Copy className='w-3 h-3 opacity-50' />}
                </button>
              )
              : <span className='text-muted-foreground/50'>N/A</span>}
          </div>
        </div>
      </DialogContent>
    </Dialog>
  )
}
