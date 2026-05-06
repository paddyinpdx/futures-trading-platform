import { api } from '@/api/client'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { useEffect, useState } from 'react'

interface IBKROrder {
  id: string
  perm_id: number
  order_id: number
  trade_id: string | null
  ticker: string
  contract_ticker: string | null
  action: string
  order_type: string
  quantity: number
  limit_price: number | null
  aux_price: number | null
  tif: string | null
  oca_group: string | null
  oca_type: number | null
  parent_order_id: number | null
  transmit: boolean | null
  outside_rth: boolean | null
  client_id: number | null
  status: string
  filled_qty: number
  remaining_qty: number
  avg_fill_price: number | null
  submitted_at: string
  last_status_at: string
}

function sourceLabel(clientId: number | null): { text: string; className: string } {
  if (clientId === null) return { text: '—', className: 'text-muted-foreground' }
  if (clientId === 1) return { text: 'Keryx', className: 'text-foreground' }
  return { text: 'Manual', className: 'text-amber-400' }
}

interface IBKROrdersDialogProps {
  isOpen: boolean
  onClose: () => void
  date: string
}

const ALIVE_STATUSES = new Set(['Submitted', 'PreSubmitted', 'PendingSubmit', 'ApiPending'])
const TERMINAL_STATUSES = new Set(['Cancelled', 'ApiCancelled', 'Inactive'])

function formatTime(timestamp: string): string {
  const d = new Date(timestamp)
  return d.toLocaleTimeString('en-US', {
    hour: 'numeric',
    minute: '2-digit',
    second: '2-digit',
    hour12: true,
  })
}

function statusColor(status: string): string {
  if (status === 'Filled') return 'text-blue-400'
  if (ALIVE_STATUSES.has(status)) return 'text-green-400'
  if (TERMINAL_STATUSES.has(status)) return 'text-muted-foreground'
  return 'text-amber-400'
}

function priceCell(order: IBKROrder): string {
  if (order.order_type === 'LMT' && order.limit_price !== null) {
    return `$${order.limit_price.toFixed(2)}`
  }
  if ((order.order_type === 'STP' || order.order_type === 'STP_LMT') && order.aux_price !== null) {
    return `$${order.aux_price.toFixed(2)}`
  }
  if (order.order_type === 'MKT') return 'MKT'
  return '-'
}

export function IBKROrdersDialog({ isOpen, onClose, date }: IBKROrdersDialogProps) {
  const [orders, setOrders] = useState<IBKROrder[]>([])
  const [loading, setLoading] = useState(false)
  const [syncing, setSyncing] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [statusFilter, setStatusFilter] = useState<'all' | 'alive' | 'terminal' | 'filled'>('all')

  const loadOrders = async (alsoSync: boolean, cancelledRef?: { value: boolean }) => {
    setLoading(true)
    setError(null)
    try {
      if (alsoSync) {
        setSyncing(true)
        try {
          await api.syncBrokerOrders()
        } catch (err) {
          console.error('IBKR order sync failed', err)
        }
        setSyncing(false)
      }
      const response = await api.getBrokerOrders(date)
      if (cancelledRef?.value) return
      setOrders(response.orders)
    } catch (err) {
      if (cancelledRef?.value) return
      setError(err instanceof Error ? err.message : 'Failed to load orders')
    } finally {
      setLoading(false)
      setSyncing(false)
    }
  }

  useEffect(() => {
    if (!isOpen || !date) return
    const cancelled = { value: false }
    // DB is authoritative — live event capture writes every order in real time.
    // Skip the sync-on-open round-trip; the explicit Refresh button handles
    // the rare case where the event listener missed something.
    loadOrders(false, cancelled)
    return () => {
      cancelled.value = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen, date])

  const filtered = orders.filter((o) => {
    if (statusFilter === 'all') return true
    if (statusFilter === 'alive') return ALIVE_STATUSES.has(o.status)
    if (statusFilter === 'terminal') return TERMINAL_STATUSES.has(o.status)
    if (statusFilter === 'filled') return o.status === 'Filled'
    return true
  })

  return (
    <Dialog open={isOpen} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className='max-w-5xl max-h-[85vh] overflow-hidden flex flex-col'>
        <DialogHeader>
          <DialogTitle>IBKR Orders</DialogTitle>
        </DialogHeader>

        <div className='flex items-center justify-between gap-3 pb-2 border-b'>
          <div className='flex gap-1 text-xs'>
            {(['all', 'alive', 'terminal', 'filled'] as const).map((key) => (
              <button
                type='button'
                key={key}
                onClick={() => setStatusFilter(key)}
                className={`px-2 py-1 rounded ${
                  statusFilter === key
                    ? 'bg-secondary text-foreground'
                    : 'text-muted-foreground hover:text-foreground'
                }`}
              >
                {key === 'all'
                  ? 'All'
                  : key === 'alive'
                  ? 'Working'
                  : key === 'terminal'
                  ? 'Cancelled'
                  : 'Filled'}
              </button>
            ))}
          </div>
          <button
            type='button'
            onClick={() => loadOrders(true)}
            disabled={loading || syncing}
            className='text-xs text-muted-foreground hover:text-foreground disabled:opacity-50'
          >
            {syncing ? 'Syncing…' : 'Refresh from IBKR'}
          </button>
        </div>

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
                <span className='text-muted-foreground'>Loading orders…</span>
              </div>
            )
            : error
            ? (
              <div className='flex items-center justify-center py-8'>
                <span className='text-red-500'>{error}</span>
              </div>
            )
            : filtered.length === 0
            ? (
              <div className='flex items-center justify-center py-8'>
                <span className='text-muted-foreground'>
                  {orders.length === 0
                    ? 'No IBKR orders for this date'
                    : 'No orders match the current filter'}
                </span>
              </div>
            )
            : (
              <div className='overflow-x-auto'>
                <div className='text-sm font-semibold text-muted-foreground mb-2'>
                  {filtered.length} of {orders.length} order{orders.length !== 1 ? 's' : ''} for
                  {' '}
                  {date}
                </div>
                <table className='w-full text-sm'>
                  <thead>
                    <tr className='border-b text-left text-muted-foreground'>
                      <th className='py-2 pr-3'>Ticker</th>
                      <th className='py-2 pr-3'>Submitted</th>
                      <th className='py-2 pr-3'>Action</th>
                      <th className='py-2 pr-3'>Type</th>
                      <th className='py-2 pr-3 text-right'>Qty</th>
                      <th className='py-2 pr-3 text-right'>Price</th>
                      <th className='py-2 pr-3'>Status</th>
                      <th className='py-2 pr-3 text-right'>Filled</th>
                      <th className='py-2 pr-3 text-right'>Avg Fill</th>
                      <th className='py-2 pr-3'>OCA</th>
                      <th className='py-2 pr-3'>Source</th>
                      <th className='py-2'>Trade</th>
                    </tr>
                  </thead>
                  <tbody className='font-mono'>
                    {filtered.map((o) => (
                      <tr key={o.id} className='border-b border-border/50'>
                        <td className='py-1.5 pr-3 text-muted-foreground'>
                          {o.contract_ticker ?? o.ticker}
                        </td>
                        <td className='py-1.5 pr-3 text-muted-foreground whitespace-nowrap'>
                          {formatTime(o.submitted_at)}
                        </td>
                        <td
                          className={`py-1.5 pr-3 ${
                            o.action === 'BUY' ? 'text-green-400' : 'text-red-400'
                          }`}
                        >
                          {o.action}
                        </td>
                        <td className='py-1.5 pr-3 text-muted-foreground'>{o.order_type}</td>
                        <td className='py-1.5 pr-3 text-right'>{o.quantity}</td>
                        <td className='py-1.5 pr-3 text-right'>{priceCell(o)}</td>
                        <td className={`py-1.5 pr-3 ${statusColor(o.status)}`}>{o.status}</td>
                        <td className='py-1.5 pr-3 text-right'>
                          {o.filled_qty > 0 ? o.filled_qty : '-'}
                        </td>
                        <td className='py-1.5 pr-3 text-right'>
                          {o.avg_fill_price !== null ? `$${o.avg_fill_price.toFixed(2)}` : '-'}
                        </td>
                        <td className='py-1.5 pr-3 text-muted-foreground text-xs'>
                          {o.oca_group ? o.oca_group.replace(/^kx_/, '') : '-'}
                        </td>
                        <td
                          className={`py-1.5 pr-3 text-xs ${sourceLabel(o.client_id).className}`}
                        >
                          {sourceLabel(o.client_id).text}
                        </td>
                        <td className='py-1.5 text-muted-foreground text-xs'>
                          {o.trade_id ? o.trade_id.substring(0, 8) : '-'}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
        </div>
      </DialogContent>
    </Dialog>
  )
}
