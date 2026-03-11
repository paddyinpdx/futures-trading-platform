import { api } from '@/api/client'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { useEffect, useState } from 'react'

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

interface OpenPositionFill {
  id: string
  exec_id: string
  order_id: number
  trade_id: string | null
  ticker: string
  side: string
  quantity: number
  contributing_qty: number
  price: number
  executed_at: string
  trade_direction: string | null
  trade_entry_price: number | null
  trade_status: string | null
}

interface OpenPositionData {
  ibkr_quantity: number
  ibkr_avg_cost: number
  ibkr_unrealized_pnl: number
  fills: OpenPositionFill[]
}

interface IBKRExecutionsDialogProps {
  isOpen: boolean
  onClose: () => void
  date: string
  ticker: string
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

function TradeLink({ fill }: { fill: OpenPositionFill }) {
  if (!fill.trade_id) return <span className='text-muted-foreground'>-</span>

  const statusColor = fill.trade_status === 'closed'
    ? 'text-red-400'
    : fill.trade_status === 'open'
    ? 'text-green-400'
    : 'text-amber-400'

  const dir = fill.trade_direction === 'long' || fill.trade_direction === 'bullish'
    ? 'LONG'
    : fill.trade_direction === 'short' || fill.trade_direction === 'bearish'
    ? 'SHORT'
    : fill.trade_direction?.toUpperCase() ?? '?'

  return (
    <span className='text-xs'>
      <span className='text-muted-foreground'>{fill.trade_id.substring(0, 8)}</span>{' '}
      <span
        className={fill.trade_direction === 'long' || fill.trade_direction === 'bullish'
          ? 'text-green-400'
          : 'text-red-400'}
      >
        {dir}
      </span>
      {fill.trade_entry_price != null && (
        <span className='text-muted-foreground'>@ ${fill.trade_entry_price.toFixed(2)}</span>
      )} <span className={statusColor}>({fill.trade_status})</span>
    </span>
  )
}

export function IBKRExecutionsDialog({ isOpen, onClose, date, ticker }: IBKRExecutionsDialogProps) {
  const [executions, setExecutions] = useState<IBKRExecution[]>([])
  const [openPosition, setOpenPosition] = useState<OpenPositionData | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!isOpen || !date || !ticker) return

    let cancelled = false

    const fetchData = async () => {
      setLoading(true)
      setError(null)
      try {
        // Sync latest fills, then fetch today's fills and open position in parallel
        await api.syncBrokerExecutions(ticker).catch(() => {})
        const [execResponse, posResponse] = await Promise.all([
          api.getBrokerExecutions(date, ticker),
          api.getOpenPositionFills(ticker).catch(() => null),
        ])
        if (!cancelled) {
          setExecutions(execResponse.executions)
          if (posResponse && posResponse.ibkr_quantity !== 0) {
            setOpenPosition({
              ibkr_quantity: posResponse.ibkr_quantity,
              ibkr_avg_cost: posResponse.ibkr_avg_cost,
              ibkr_unrealized_pnl: posResponse.ibkr_unrealized_pnl,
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
  }, [isOpen, date, ticker])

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
          <DialogTitle>IBKR Fills ({date})</DialogTitle>
        </DialogHeader>

        <div className='flex-1 overflow-y-auto'>
          {/* Currently Open on IBKR */}
          {openPosition && (
            <div className='mb-4 rounded-lg border border-amber-500/30 bg-amber-500/5 p-3'>
              <div className='flex items-center gap-2 mb-2'>
                <span className='text-amber-400 font-semibold text-sm'>Currently Open on IBKR</span>
              </div>
              <div className='flex items-baseline gap-3 mb-3 font-mono text-sm'>
                <span className='text-white font-semibold'>{ticker}</span>
                <span
                  className={openPosition.ibkr_quantity > 0 ? 'text-green-400' : 'text-red-400'}
                >
                  {openPosition.ibkr_quantity > 0 ? 'LONG' : 'SHORT'}{' '}
                  {Math.abs(openPosition.ibkr_quantity)}
                </span>
                <span className='text-muted-foreground'>
                  Avg ${openPosition.ibkr_avg_cost.toFixed(2)}
                </span>
                <span
                  className={openPosition.ibkr_unrealized_pnl >= 0
                    ? 'text-green-400'
                    : 'text-red-400'}
                >
                  {openPosition.ibkr_unrealized_pnl >= 0 ? '+' : ''}
                  ${openPosition.ibkr_unrealized_pnl.toFixed(2)}
                </span>
              </div>
              {openPosition.fills.length > 0 && (
                <table className='w-full text-xs font-mono'>
                  <thead>
                    <tr className='text-left text-muted-foreground'>
                      <th className='py-1 pr-2'>Date/Time</th>
                      <th className='py-1 pr-2'>Side</th>
                      <th className='py-1 pr-2 text-right'>Qty</th>
                      <th className='py-1 pr-2 text-right'>Price</th>
                      <th className='py-1'>Trade</th>
                    </tr>
                  </thead>
                  <tbody>
                    {openPosition.fills.map((fill) => (
                      <tr key={fill.id} className='border-t border-border/30'>
                        <td className='py-1 pr-2 text-muted-foreground whitespace-nowrap'>
                          {formatDateTime(fill.executed_at)}
                        </td>
                        <td
                          className={`py-1 pr-2 ${
                            fill.side === 'BOT' ? 'text-green-400' : 'text-red-400'
                          }`}
                        >
                          {fill.side}
                        </td>
                        <td className='py-1 pr-2 text-right'>
                          {fill.contributing_qty !== fill.quantity
                            ? (
                              <>
                                {fill.contributing_qty}
                                <span className='text-muted-foreground'>/{fill.quantity}</span>
                              </>
                            )
                            : fill.quantity}
                        </td>
                        <td className='py-1 pr-2 text-right'>${fill.price.toFixed(2)}</td>
                        <td className='py-1'>
                          <TradeLink fill={fill} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
              {openPosition.fills.length === 0 && (
                <div className='text-xs text-muted-foreground'>
                  Could not determine contributing fills
                </div>
              )}
            </div>
          )}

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
                      <th className='py-2'>Trade</th>
                    </tr>
                  </thead>
                  <tbody className='font-mono'>
                    {executions.map((ex) => (
                      <tr key={ex.id} className='border-b border-border/50'>
                        <td className='py-1.5 pr-3 text-muted-foreground'>{ex.ticker}</td>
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
                            ex.side === 'BOT'
                              ? 'text-muted-foreground'
                              : ex.realized_pnl != null
                              ? ex.realized_pnl >= 0 ? 'text-green-400' : 'text-red-400'
                              : ''
                          }`}
                        >
                          {ex.side === 'BOT'
                            ? 'N/A'
                            : ex.realized_pnl != null
                            ? `$${ex.realized_pnl.toFixed(2)}`
                            : '-'}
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
