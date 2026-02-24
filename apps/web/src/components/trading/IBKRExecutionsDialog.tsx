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

export function IBKRExecutionsDialog({ isOpen, onClose, date, ticker }: IBKRExecutionsDialogProps) {
  const [executions, setExecutions] = useState<IBKRExecution[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!isOpen || !date || !ticker) return

    let cancelled = false

    const fetchExecutions = async () => {
      setLoading(true)
      setError(null)
      try {
        // Sync latest fills from IBKR before fetching
        await api.syncBrokerExecutions(ticker).catch(() => {})
        const response = await api.getBrokerExecutions(date, ticker)
        if (!cancelled) {
          setExecutions(response.executions)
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

    fetchExecutions()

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
          <DialogTitle>IBKR Fills - {ticker} ({date})</DialogTitle>
        </DialogHeader>

        <div className='flex-1 overflow-y-auto'>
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
                      <th className='py-2 pr-3'>Time</th>
                      <th className='py-2 pr-3'>Side</th>
                      <th className='py-2 pr-3 text-right'>Qty</th>
                      <th className='py-2 pr-3 text-right'>Price</th>
                      <th className='py-2 pr-3 text-right'>Avg Price</th>
                      <th className='py-2 pr-3'>Exchange</th>
                      <th className='py-2 pr-3 text-right'>Commission</th>
                      <th className='py-2 pr-3 text-right'>P&L</th>
                      <th className='py-2'>Trade</th>
                    </tr>
                  </thead>
                  <tbody className='font-mono'>
                    {executions.map((ex) => (
                      <tr key={ex.id} className='border-b border-border/50'>
                        <td className='py-1.5 pr-3 text-muted-foreground whitespace-nowrap'>
                          {formatTime(ex.executed_at)}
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
                          className={`py-1.5 pr-3 text-right ${
                            ex.realized_pnl != null
                              ? ex.realized_pnl >= 0 ? 'text-green-400' : 'text-red-400'
                              : ''
                          }`}
                        >
                          {ex.realized_pnl != null ? `$${ex.realized_pnl.toFixed(2)}` : '-'}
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
