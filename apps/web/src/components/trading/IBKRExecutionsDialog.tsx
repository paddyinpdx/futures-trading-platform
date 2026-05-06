import { api } from '@/api/client'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { AlertTriangle } from 'lucide-react'
import { useEffect, useState } from 'react'

interface IBKRExecution {
  id: string
  exec_id: string
  order_id: number
  trade_id: string | null
  ticker: string
  contract_ticker?: string | null
  side: string
  quantity: number
  price: number
  avg_price: number
  exchange: string
  commission: number | null
  realized_pnl: number | null
  client_id: number | null
  executed_at: string
  trade_direction: string | null
}

function sourceLabel(clientId: number | null): { text: string; className: string } {
  if (clientId === null) return { text: '—', className: 'text-muted-foreground' }
  if (clientId === 1) return { text: 'Keryx', className: 'text-foreground' }
  return { text: 'Manual', className: 'text-amber-400' }
}

interface OpenPositionFill {
  id: string
  exec_id: string
  order_id: number
  trade_id: string | null
  ticker: string
  side: string
  quantity: number
  price: number
  executed_at: string
  trade_direction: string | null
  trade_entry_price: number | null
  trade_status: string | null
}

interface OpenPositionSummary {
  ticker: string
  ibkr_quantity: number
  ibkr_avg_cost: number
  ibkr_unrealized_pnl: number
  keryx_quantity: number
  mismatch: boolean
}

interface OpenPositionData {
  positions: OpenPositionSummary[]
  fills: OpenPositionFill[]
}

interface IBKRExecutionsDialogProps {
  isOpen: boolean
  onClose: () => void
  date: string
}

function formatTime(timestamp: string): string {
  const d = new Date(timestamp)
  return d.toLocaleTimeString('en-US', {
    hour: 'numeric',
    minute: '2-digit',
    second: '2-digit',
    hour12: true,
  })
}

function formatDateTime(timestamp: string): string {
  const d = new Date(timestamp)
  const date = d.toLocaleDateString('en-US', {
    month: '2-digit',
    day: '2-digit',
    year: 'numeric',
  })
  const time = d.toLocaleTimeString('en-US', {
    hour: 'numeric',
    minute: '2-digit',
    hour12: true,
  })
  return `${date} ${time}`
}

function isEntryFill(ex: IBKRExecution): boolean {
  if (!ex.trade_direction) return ex.side === 'BOT'
  const isLong = ex.trade_direction === 'long' || ex.trade_direction === 'bullish'
  return isLong ? ex.side === 'BOT' : ex.side === 'SLD'
}

export function IBKRExecutionsDialog({ isOpen, onClose, date }: IBKRExecutionsDialogProps) {
  const [executions, setExecutions] = useState<IBKRExecution[]>([])
  const [openPosition, setOpenPosition] = useState<OpenPositionData | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!isOpen || !date) return

    let cancelled = false

    const fetchData = async () => {
      setLoading(true)
      setError(null)
      try {
        // Sync latest fills, then fetch today's fills and open position in parallel
        await api.syncBrokerExecutions().catch(() => {})
        const [execResponse, posResponse] = await Promise.all([
          api.getBrokerExecutions(date),
          api.getOpenPositionFills().catch(() => null),
        ])
        if (!cancelled) {
          setExecutions(execResponse.executions)
          if (posResponse && posResponse.positions.length > 0) {
            setOpenPosition({
              positions: posResponse.positions,
              fills: posResponse.fills,
            })
          } else {
            setOpenPosition(null)
          }
        }
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : 'Failed to load executions')
        }
      } finally {
        if (!cancelled) {
          setLoading(false)
        }
      }
    }

    fetchData()

    return () => {
      cancelled = true
    }
  }, [isOpen, date])

  const totalCommission = executions.reduce(
    (sum, ex) => sum + (ex.commission ?? 0),
    0,
  )
  const totalPnl = executions.reduce(
    (sum, ex) => sum + (ex.realized_pnl ?? 0),
    0,
  )

  return (
    <Dialog open={isOpen} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className='max-w-3xl max-h-[80vh] overflow-hidden flex flex-col'>
        <DialogHeader>
          <DialogTitle>IBKR Fills</DialogTitle>
        </DialogHeader>

        <div className='flex-1 overflow-y-auto'>
          {/* Currently Open on IBKR */}
          {openPosition && (
            <div className='mb-4'>
              <div className='text-sm font-semibold text-muted-foreground mb-2'>
                Currently Open on IBKR
              </div>
              {/* Position summary lines */}
              <div className='flex flex-col gap-1 mb-3'>
                {openPosition.positions.map((pos) => (
                  <div key={pos.ticker} className='flex items-baseline gap-3 font-mono text-sm'>
                    <span className='text-white font-semibold'>{pos.ticker}</span>
                    <span
                      className={pos.ibkr_quantity > 0 ? 'text-green-400' : 'text-red-400'}
                    >
                      {pos.ibkr_quantity > 0 ? 'LONG' : 'SHORT'} {Math.abs(pos.ibkr_quantity)}
                    </span>
                    <span className='text-muted-foreground'>
                      Avg ${pos.ibkr_avg_cost.toFixed(2)}
                    </span>
                    <span
                      className={pos.ibkr_unrealized_pnl >= 0
                        ? 'text-green-400'
                        : 'text-red-400'}
                    >
                      ${pos.ibkr_unrealized_pnl.toFixed(2)}
                    </span>
                    {pos.mismatch && (
                      <span className='relative group cursor-help'>
                        <AlertTriangle className='h-3.5 w-3.5 text-amber-400 inline' />
                        <span className='invisible group-hover:visible absolute bottom-full left-1/2 -translate-x-1/2 mb-1 px-2 py-1 text-xs bg-popover border rounded shadow-lg whitespace-nowrap z-50'>
                          IBKR: {Math.abs(pos.ibkr_quantity)} · Keryx open trades:{' '}
                          {Math.abs(pos.keryx_quantity)}
                        </span>
                      </span>
                    )}
                  </div>
                ))}
              </div>
              {/* Fills from open trades */}
              {openPosition.fills.length > 0 && (
                <div className='overflow-x-auto'>
                  <table className='w-full text-sm'>
                    <thead>
                      <tr className='border-b text-left text-muted-foreground'>
                        <th className='py-2 pr-3'>Ticker</th>
                        <th className='py-2 pr-3'>Date/Time</th>
                        <th className='py-2 pr-3'>Side</th>
                        <th className='py-2 pr-3 text-right'>Qty</th>
                        <th className='py-2 pr-3 text-right'>Price</th>
                        <th className='py-2 pr-3'>Direction</th>
                        <th className='py-2'>Trade</th>
                      </tr>
                    </thead>
                    <tbody className='font-mono'>
                      {openPosition.fills.map((fill) => (
                        <tr key={fill.id} className='border-b border-border/50'>
                          <td className='py-1.5 pr-3 text-muted-foreground'>{fill.ticker}</td>
                          <td className='py-1.5 pr-3 text-muted-foreground whitespace-nowrap'>
                            {formatDateTime(fill.executed_at)}
                          </td>
                          <td
                            className={`py-1.5 pr-3 ${
                              fill.side === 'BOT' ? 'text-green-400' : 'text-red-400'
                            }`}
                          >
                            {fill.side}
                          </td>
                          <td className='py-1.5 pr-3 text-right'>{fill.quantity}</td>
                          <td className='py-1.5 pr-3 text-right'>${fill.price.toFixed(2)}</td>
                          <td className='py-1.5 pr-3'>
                            {fill.trade_direction && (
                              <span
                                className={`text-xs ${
                                  fill.trade_direction === 'long'
                                    || fill.trade_direction === 'bullish'
                                    ? 'text-green-400'
                                    : 'text-red-400'
                                }`}
                              >
                                {(fill.trade_direction === 'long'
                                    || fill.trade_direction === 'bullish')
                                  ? 'LONG'
                                  : 'SHORT'}
                              </span>
                            )}
                          </td>
                          <td className='py-1.5'>
                            {fill.trade_id
                              ? (
                                <span className='text-xs text-muted-foreground'>
                                  {fill.trade_id.substring(0, 8)}
                                </span>
                              )
                              : <span className='text-muted-foreground'>-</span>}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              {openPosition.fills.length === 0 && (
                <div className='text-xs text-muted-foreground'>
                  No Keryx trade fills for open positions
                </div>
              )}
              <div className='border-b border-border mt-4' />
            </div>
          )}

          {/* Daily fills section */}
          {loading
            ? (
              <div className='flex items-center justify-center py-8 gap-2'>
                <svg className='animate-spin h-4 w-4 text-muted-foreground' viewBox='0 0 24 24'>
                  <circle
                    className='opacity-25'
                    cx='12'
                    cy='12'
                    r='10'
                    stroke='currentColor'
                    strokeWidth='4'
                    fill='none'
                  />
                  <path
                    className='opacity-75'
                    fill='currentColor'
                    d='M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z'
                  />
                </svg>
                <span className='text-muted-foreground'>Syncing from IBKR...</span>
              </div>
            )
            : error
            ? (
              <div className='flex items-center justify-center py-8'>
                <span className='text-red-500'>{error}</span>
              </div>
            )
            : executions.length === 0
            ? (
              <div className='flex items-center justify-center py-8'>
                <span className='text-muted-foreground'>No IBKR fills for this date</span>
              </div>
            )
            : (
              <div className='overflow-x-auto'>
                <div className='text-sm font-semibold text-muted-foreground mb-2'>
                  Fills for {date}
                </div>
                <table className='w-full text-sm'>
                  <thead>
                    <tr className='border-b text-left text-muted-foreground'>
                      <th className='py-2 pr-3'>Ticker</th>
                      <th className='py-2 pr-3'>Time</th>
                      <th className='py-2 pr-3'>Side</th>
                      <th className='py-2 pr-3 text-right'>Qty</th>
                      <th className='py-2 pr-3 text-right'>Price</th>
                      <th className='py-2 pr-3 text-right'>Avg Price</th>
                      <th className='py-2 pr-3 text-right'>Commission</th>
                      <th className='py-2 pr-3 text-right'>P&L</th>
                      <th className='py-2 pr-3'>Source</th>
                      <th className='py-2'>Trade</th>
                    </tr>
                  </thead>
                  <tbody className='font-mono'>
                    {executions.map((ex) => (
                      <tr key={ex.id} className='border-b border-border/50'>
                        <td className='py-1.5 pr-3 text-muted-foreground'>
                          {ex.contract_ticker ?? ex.ticker}
                        </td>
                        <td className='py-1.5 pr-3 text-muted-foreground whitespace-nowrap'>
                          {formatTime(ex.executed_at)}
                        </td>
                        <td
                          className={`py-1.5 pr-3 ${
                            ex.side === 'BOT' ? 'text-green-400' : 'text-red-400'
                          }`}
                        >
                          {ex.side}
                        </td>
                        <td className='py-1.5 pr-3 text-right'>{ex.quantity}</td>
                        <td className='py-1.5 pr-3 text-right'>{ex.price.toFixed(2)}</td>
                        <td className='py-1.5 pr-3 text-right'>{ex.avg_price.toFixed(2)}</td>
                        <td className='py-1.5 pr-3 text-right'>
                          {ex.commission != null ? `$${ex.commission.toFixed(2)}` : '-'}
                        </td>
                        <td
                          className={`py-1.5 pr-3 text-right ${
                            isEntryFill(ex)
                              ? 'text-muted-foreground'
                              : ex.realized_pnl != null
                              ? ex.realized_pnl >= 0 ? 'text-green-400' : 'text-red-400'
                              : ''
                          }`}
                        >
                          {isEntryFill(ex)
                            ? 'N/A'
                            : ex.realized_pnl != null
                            ? `$${ex.realized_pnl.toFixed(2)}`
                            : '-'}
                        </td>
                        <td
                          className={`py-1.5 pr-3 text-xs ${sourceLabel(ex.client_id).className}`}
                        >
                          {sourceLabel(ex.client_id).text}
                        </td>
                        <td className='py-1.5 text-muted-foreground text-xs'>
                          {ex.trade_id ? ex.trade_id.substring(0, 8) : '-'}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>

                {/* Summary row */}
                <div className='flex gap-6 pt-3 border-t text-sm font-mono'>
                  <span className='text-muted-foreground'>
                    {executions.length} fill{executions.length !== 1 ? 's' : ''}
                  </span>
                  {totalCommission > 0 && (
                    <span className='text-muted-foreground'>
                      Total commission: ${totalCommission.toFixed(2)}
                    </span>
                  )}
                  {totalPnl !== 0 && (
                    <span className={totalPnl >= 0 ? 'text-green-400' : 'text-red-400'}>
                      Total P&L: ${totalPnl.toFixed(2)}
                    </span>
                  )}
                </div>
              </div>
            )}
        </div>
      </DialogContent>
    </Dialog>
  )
}
