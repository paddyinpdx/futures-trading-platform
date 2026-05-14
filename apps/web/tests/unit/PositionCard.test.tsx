import type { Position } from '@/api/types'
import { PositionCard } from '@/components/trading/PositionCard'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '../utils'

const closeTradeMock = vi.fn().mockResolvedValue(undefined)
const cancelPendingOrderMock = vi.fn().mockResolvedValue(undefined)

vi.mock('@/api/client', async () => {
  const actual = await vi.importActual<typeof import('@/api/client')>('@/api/client')
  return {
    ...actual,
    api: {
      ...actual.api,
      closeTrade: (...args: unknown[]) => closeTradeMock(...args),
      cancelPendingOrder: (...args: unknown[]) => cancelPendingOrderMock(...args),
    },
  }
})

beforeEach(() => {
  closeTradeMock.mockClear()
  cancelPendingOrderMock.mockClear()
})

function makePosition(overrides: Partial<Position> = {}): Position {
  return {
    id: 'trade-abc',
    opened_at: new Date().toISOString(),
    ticker: 'MES',
    trading_account: 'Test',
    direction: 'long',
    instrument_type: 'future',
    contract_multiplier: 5,
    entry_price: 6000,
    current_price: 6010,
    points: 10,
    pnl_pct: 0.001,
    pnl_dollars: 100,
    peak_pnl_pts: 12,
    peak_pnl_dollars: 120,
    max_drawdown_pts: 0,
    max_drawdown_dollars: 0,
    tighter_stop_triggered: false,
    manual: true,
    qualification_details: null,
    trade_alert: null,
    remaining_quantity: 2,
    initial_quantity: 2,
    status: 'open',
    ...overrides,
  }
}

describe('PositionCard — open trade close callback', () => {
  it('clicking Close Position then "Close All" calls api.closeTrade and onClose', async () => {
    const onClose = vi.fn()
    render(<PositionCard position={makePosition()} onClose={onClose} />)

    screen.getByRole('button', { name: /close position/i }).click()
    // Confirm dialog
    const confirmBtn = await screen.findByRole('button', { name: /close all/i })
    confirmBtn.click()

    await waitFor(() => {
      expect(closeTradeMock).toHaveBeenCalledWith('trade-abc', undefined)
    })
    await waitFor(() => {
      expect(onClose).toHaveBeenCalled()
    })
  })

  it('partial close (1 of 2) passes the quantity to api.closeTrade', async () => {
    const onClose = vi.fn()
    render(<PositionCard position={makePosition()} onClose={onClose} />)

    screen.getByRole('button', { name: /close position/i }).click()

    // The dialog has − and + buttons + an input. Decrement to 1.
    const minusBtn = await screen.findByRole('button', { name: '−' })
    minusBtn.click()

    const confirmBtn = await screen.findByRole('button', { name: /close 1 of 2/i })
    confirmBtn.click()

    await waitFor(() => {
      expect(closeTradeMock).toHaveBeenCalledWith('trade-abc', 1)
    })
  })

  it('does NOT show Close Position button when isClosed=true', () => {
    render(<PositionCard position={makePosition()} isClosed />)
    expect(screen.queryByRole('button', { name: /close position/i })).not.toBeInTheDocument()
  })
})

describe('PositionCard — pending order callbacks', () => {
  function makePending(overrides: Partial<Position> = {}): Position {
    return makePosition({
      status: 'pending',
      limit_price: 5995,
      ...overrides,
    })
  }

  it('clicking Edit fires onEditPending with the position', () => {
    const onEdit = vi.fn()
    const pos = makePending()
    render(<PositionCard position={pos} isPending onEditPending={onEdit} />)

    screen.getByRole('button', { name: /edit/i }).click()
    expect(onEdit).toHaveBeenCalledWith(pos)
  })

  it('clicking Cancel then "Cancel Order" calls api.cancelPendingOrder + onCancelPending', async () => {
    const onCancelPending = vi.fn()
    render(
      <PositionCard
        position={makePending()}
        isPending
        onCancelPending={onCancelPending}
      />,
    )

    screen.getByRole('button', { name: 'Cancel' }).click()
    const confirmBtn = await screen.findByRole('button', { name: /^cancel order$/i })
    confirmBtn.click()

    await waitFor(() => {
      expect(cancelPendingOrderMock).toHaveBeenCalledWith('trade-abc')
    })
    await waitFor(() => {
      expect(onCancelPending).toHaveBeenCalled()
    })
  })

  it('cancelled pending hides Edit/Cancel buttons', () => {
    render(
      <PositionCard
        position={makePending({ status: 'cancelled' })}
        isPending
        onEditPending={() => {}}
        onCancelPending={() => {}}
      />,
    )
    expect(screen.queryByRole('button', { name: /edit/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^cancel$/i })).not.toBeInTheDocument()
  })

  it('warns about market-close when a bracket derives as open', async () => {
    // Post-migration 145: per-leg status columns are dropped; the bracket
    // exposes `derived_state` from the backend (computed from
    // trade_orders_keryx + trade_orders_ibkr). Column names are now
    // ibkr_entry_order_id / ibkr_stop_order_id / ibkr_tp_order_id (bigint),
    // and tp_rank replaces target_index.
    const onCancelPending = vi.fn()
    render(
      <PositionCard
        position={makePending({
          brackets: [
            {
              id: 'b1',
              tp_rank: 1,
              quantity: 1,
              ibkr_entry_order_id: 101,
              ibkr_stop_order_id: 102,
              ibkr_tp_order_id: 103,
              derived_state: 'open',
            },
          ],
        })}
        isPending
        onCancelPending={onCancelPending}
      />,
    )

    screen.getByRole('button', { name: 'Cancel' }).click()
    expect(await screen.findByText(/cancel will close open position/i)).toBeInTheDocument()
    expect(
      screen.getByText(/this trade has open ibkr brackets/i),
    ).toBeInTheDocument()
    const confirmBtn = await screen.findByRole('button', { name: /market-close position/i })
    confirmBtn.click()

    await waitFor(() => {
      expect(cancelPendingOrderMock).toHaveBeenCalledWith('trade-abc')
    })
    await waitFor(() => {
      expect(onCancelPending).toHaveBeenCalled()
    })
  })
})
