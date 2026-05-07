import { api } from '@/api/client'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { formatPrice } from '@/lib/utils'
import { AlertTriangle, ChevronDown, ChevronRight } from 'lucide-react'
import { Fragment, useEffect, useState } from 'react'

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
  client_id: number | null
  executed_at: string
  trade_direction: string | null
}

interface OpenPositionSummary {
  ticker: string
  ibkr_quantity: number
  ibkr_avg_cost: number
  ibkr_unrealized_pnl: number
  keryx_quantity: number
  mismatch: boolean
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
const TERMINAL_CANCELLED = new Set(['Cancelled', 'ApiCancelled', 'Inactive'])

function formatTime(timestamp: string): string {
  const d = new Date(timestamp)
  return d.toLocaleTimeString('en-US', {
    hour: 'numeric',
    minute: '2-digit',
    second: '2-digit',
    hour12: true,
  })
}

function isEntryFill(ex: IBKRExecution): boolean {
  if (!ex.trade_direction) return ex.side === 'BOT'
  const isLong = ex.trade_direction === 'long' || ex.trade_direction === 'bullish'
  return isLong ? ex.side === 'BOT' : ex.side === 'SLD'
}

function statusColor(status: string): string {
  if (status === 'Filled') return 'text-blue-400'
  if (ALIVE_STATUSES.has(status)) return 'text-green-400'
  if (TERMINAL_CANCELLED.has(status)) return 'text-muted-foreground'
  return 'text-amber-400'
}

function priceCell(order: IBKROrder): string {
  if (order.order_type === 'LMT' && order.limit_price !== null) {
    return `$${formatPrice(order.limit_price)}`
  }
  if ((order.order_type === 'STP' || order.order_type === 'STP_LMT') && order.aux_price !== null) {
    return `$${formatPrice(order.aux_price)}`
  }
  if (order.order_type === 'MKT') return 'MKT'
  return '-'
}

export function IBKROrdersDialog({ isOpen, onClose, date }: IBKROrdersDialogProps) {
  const [orders, setOrders] = useState<IBKROrder[]>([])
  const [fillsByOrderId, setFillsByOrderId] = useState<Map<number, IBKRExecution[]>>(new Map())
  const [positions, setPositions] = useState<OpenPositionSummary[]>([])
  const [expanded, setExpanded] = useState<Set<string>>(new Set())
  const [loading, setLoading] = useState(false)
  const [syncing, setSyncing] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [showCancelled, setShowCancelled] = useState(false)

  const loadAll = async (alsoSync: boolean, cancelledRef?: { value: boolean }) => {
    setLoading(true)
    setError(null)
    try {
      if (alsoSync) {
        setSyncing(true)
        await Promise.all([
          api.syncBrokerOrders().catch((err) => console.error('Order sync failed', err)),
          api.syncBrokerExecutions().catch((err) => console.error('Execution sync failed', err)),
        ])
        setSyncing(false)
      }
      const [ordersResp, execResp, posResp] = await Promise.all([
        api.getBrokerOrders(date),
        api.getBrokerExecutions(date),
        api.getOpenPositionFills().catch(() => null),
      ])
      if (cancelledRef?.value) return
      setOrders(ordersResp.orders)
      const map = new Map<number, IBKRExecution[]>()
      for (const ex of execResp.executions) {
        const list = map.get(ex.order_id) ?? []
        list.push(ex)
        map.set(ex.order_id, list)
      }
      for (const list of map.values()) {
        list.sort((a, b) => new Date(a.executed_at).getTime() - new Date(b.executed_at).getTime())
      }
      setFillsByOrderId(map)
      setPositions(posResp?.positions ?? [])
    } catch (err) {
      if (cancelledRef?.value) return
      setError(err instanceof Error ? err.message : 'Failed to load orders')
    } finally {
      setLoading(false)
      setSyncing(false)
    }
  }

  // Auto-sync from IBKR every time the dialog opens. The DB lags real-time when
  // event capture missed something, so a sync on open keeps the view fresh.
  useEffect(() => {
    if (!isOpen || !date) return
    const cancelled = { value: false }
    setExpanded(new Set())
    loadAll(true, cancelled)
    return () => {
      cancelled.value = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen, date])

  const toggleExpand = (id: string) => {
    setExpanded(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const visible = showCancelled
    ? orders
    : orders.filter(o => !TERMINAL_CANCELLED.has(o.status))

  let totalCommission = 0
  let totalPnl = 0
  for (const o of visible) {
    const fills = fillsByOrderId.get(o.order_id) ?? []
    for (const f of fills) {
      totalCommission += f.commission ?? 0
      if (!isEntryFill(f) && f.realized_pnl != null) totalPnl += f.realized_pnl
    }
  }

  const orderRollups = (order: IBKROrder): { commission: number | null; pnl: number | null } => {
    const fills = fillsByOrderId.get(order.order_id) ?? []
    if (fills.length === 0) return { commission: null, pnl: null }
    let c: number | null = null
    let p: number | null = null
    for (const f of fills) {
      if (f.commission != null) c = (c ?? 0) + f.commission
      if (!isEntryFill(f) && f.realized_pnl != null) p = (p ?? 0) + f.realized_pnl
    }
    return { commission: c, pnl: p }
  }

  return (
    <Dialog open={isOpen} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className='max-w-6xl max-h-[85vh] overflow-hidden flex flex-col'>
        <DialogHeader>
          <DialogTitle>IBKR Orders</DialogTitle>
        </DialogHeader>

        {/* Currently Open on IBKR */}
        {positions.length > 0 && (
          <div className='pb-2 border-b'>
            <div className='text-sm font-semibold text-muted-foreground mb-2'>
              Currently Open on IBKR
            </div>
            <div className='flex flex-col gap-1'>
              {positions.map((pos) => (
                <div key={pos.ticker} className='flex items-baseline gap-3 font-mono text-sm'>
                  <span className='text-white font-semibold'>{pos.ticker}</span>
                  <span className={pos.ibkr_quantity > 0 ? 'text-green-400' : 'text-red-400'}>
                    {pos.ibkr_quantity > 0 ? 'LONG' : 'SHORT'} {Math.abs(pos.ibkr_quantity)}
                  </span>
                  <span className='text-muted-foreground'>
                    Avg ${formatPrice(pos.ibkr_avg_cost)}
                  </span>
                  <span
                    className={pos.ibkr_unrealized_pnl >= 0 ? 'text-green-400' : 'text-red-400'}
                  >
                    ${formatPrice(pos.ibkr_unrealized_pnl)}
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
          </div>
        )}

        <div className='flex items-center justify-between gap-3 pt-2 pb-2 border-b'>
          <label className='flex items-center gap-2 text-xs text-muted-foreground cursor-pointer'>
            <input
              type='checkbox'
              checked={showCancelled}
              onChange={(e) => setShowCancelled(e.target.checked)}
              className='h-3.5 w-3.5'
            />
            Show Cancelled
          </label>
          <button
            type='button'
            onClick={() => loadAll(true)}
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
                <span className='text-muted-foreground'>
                  {syncing ? 'Syncing from IBKR…' : 'Loading orders…'}
                </span>
              </div>
            )
            : error
            ? (
              <div className='flex items-center justify-center py-8'>
                <span className='text-red-500'>{error}</span>
              </div>
            )
            : visible.length === 0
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
                  {visible.length} of {orders.length} order{orders.length !== 1 ? 's' : ''} for{' '}
                  {date}
                </div>
                <table className='w-full text-sm'>
                  <thead>
                    <tr className='border-b text-left text-muted-foreground'>
                      <th className='py-2 w-6'></th>
                      <th className='py-2 pr-3'>Ticker</th>
                      <th className='py-2 pr-3'>Submitted</th>
                      <th className='py-2 pr-3'>Action</th>
                      <th className='py-2 pr-3'>Type</th>
                      <th className='py-2 pr-3 text-right'>Qty</th>
                      <th className='py-2 pr-3 text-right'>Price</th>
                      <th className='py-2 pr-3'>Status</th>
                      <th className='py-2 pr-3 text-right'>Filled</th>
                      <th className='py-2 pr-3 text-right'>Avg Fill</th>
                      <th className='py-2 pr-3 text-right'>Comm.</th>
                      <th className='py-2 pr-3 text-right'>P&L</th>
                      <th className='py-2 pr-3'>OCA</th>
                      <th className='py-2 pr-3'>Source</th>
                      <th className='py-2'>Trade</th>
                    </tr>
                  </thead>
                  <tbody className='font-mono'>
                    {visible.map((o) => {
                      const fills = fillsByOrderId.get(o.order_id) ?? []
                      const hasFills = fills.length > 0
                      const isExpanded = expanded.has(o.id)
                      const { commission, pnl } = orderRollups(o)
                      return (
                        <Fragment key={o.id}>
                          <tr
                            className={`border-b border-border/50 ${
                              hasFills ? 'cursor-pointer hover:bg-muted/30' : ''
                            }`}
                            onClick={() => hasFills && toggleExpand(o.id)}
                          >
                            <td className='py-1.5 pl-1 text-muted-foreground'>
                              {hasFills && (
                                isExpanded
                                  ? <ChevronDown className='h-3.5 w-3.5' />
                                  : <ChevronRight className='h-3.5 w-3.5' />
                              )}
                            </td>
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
                              {o.avg_fill_price !== null
                                ? `$${formatPrice(o.avg_fill_price)}`
                                : '-'}
                            </td>
                            <td className='py-1.5 pr-3 text-right text-muted-foreground'>
                              {commission != null ? `$${formatPrice(commission)}` : '-'}
                            </td>
                            <td
                              className={`py-1.5 pr-3 text-right ${
                                pnl != null
                                  ? pnl >= 0 ? 'text-green-400' : 'text-red-400'
                                  : 'text-muted-foreground'
                              }`}
                            >
                              {pnl != null ? `$${formatPrice(pnl)}` : '-'}
                            </td>
                            <td className='py-1.5 pr-3 text-muted-foreground text-xs'>
                              {o.oca_group ? o.oca_group.replace(/^kx_/, '') : '-'}
                            </td>
                            <td
                              className={`py-1.5 pr-3 text-xs ${
                                sourceLabel(o.client_id).className
                              }`}
                            >
                              {sourceLabel(o.client_id).text}
                            </td>
                            <td className='py-1.5 text-muted-foreground text-xs'>
                              {o.trade_id ? o.trade_id.substring(0, 8) : '-'}
                            </td>
                          </tr>
                          {isExpanded && hasFills && (
                            <tr className='border-b border-border/50'>
                              <td colSpan={15} className='py-2 pl-8 pr-3 bg-muted/10'>
                                <div className='text-xs text-muted-foreground mb-1'>
                                  {fills.length} fill{fills.length !== 1 ? 's' : ''}
                                </div>
                                <table className='w-full text-xs'>
                                  <thead>
                                    <tr className='text-left text-muted-foreground'>
                                      <th className='py-1 pr-3'>Time</th>
                                      <th className='py-1 pr-3'>Side</th>
                                      <th className='py-1 pr-3 text-right'>Qty</th>
                                      <th className='py-1 pr-3 text-right'>Price</th>
                                      <th className='py-1 pr-3 text-right'>Avg Price</th>
                                      <th className='py-1 pr-3 text-right'>Commission</th>
                                      <th className='py-1 pr-3 text-right'>Realized P&L</th>
                                    </tr>
                                  </thead>
                                  <tbody>
                                    {fills.map((f) => (
                                      <tr key={f.id}>
                                        <td className='py-1 pr-3 text-muted-foreground'>
                                          {formatTime(f.executed_at)}
                                        </td>
                                        <td
                                          className={`py-1 pr-3 ${
                                            f.side === 'BOT' ? 'text-green-400' : 'text-red-400'
                                          }`}
                                        >
                                          {f.side}
                                        </td>
                                        <td className='py-1 pr-3 text-right'>{f.quantity}</td>
                                        <td className='py-1 pr-3 text-right'>
                                          {formatPrice(f.price)}
                                        </td>
                                        <td className='py-1 pr-3 text-right'>
                                          {formatPrice(f.avg_price)}
                                        </td>
                                        <td className='py-1 pr-3 text-right text-muted-foreground'>
                                          {f.commission != null
                                            ? `$${formatPrice(f.commission)}`
                                            : '-'}
                                        </td>
                                        <td
                                          className={`py-1 pr-3 text-right ${
                                            isEntryFill(f)
                                              ? 'text-muted-foreground'
                                              : f.realized_pnl != null
                                              ? f.realized_pnl >= 0
                                                ? 'text-green-400'
                                                : 'text-red-400'
                                              : ''
                                          }`}
                                        >
                                          {isEntryFill(f)
                                            ? 'N/A'
                                            : f.realized_pnl != null
                                            ? `$${formatPrice(f.realized_pnl)}`
                                            : '-'}
                                        </td>
                                      </tr>
                                    ))}
                                  </tbody>
                                </table>
                              </td>
                            </tr>
                          )}
                        </Fragment>
                      )
                    })}
                  </tbody>
                </table>

                {(totalCommission > 0 || totalPnl !== 0) && (
                  <div className='flex gap-6 pt-3 border-t text-sm font-mono'>
                    <span className={totalPnl >= 0 ? 'text-green-400' : 'text-red-400'}>
                      Gross P&L: ${formatPrice(totalPnl)}
                    </span>
                    <span className='text-muted-foreground'>
                      Commissions: ${formatPrice(totalCommission)}
                    </span>
                    {(() => {
                      const net = totalPnl - totalCommission
                      return (
                        <span className={net >= 0 ? 'text-green-400' : 'text-red-400'}>
                          Net P&L: ${formatPrice(net)}
                        </span>
                      )
                    })()}
                  </div>
                )}
              </div>
            )}
        </div>
      </DialogContent>
    </Dialog>
  )
}
