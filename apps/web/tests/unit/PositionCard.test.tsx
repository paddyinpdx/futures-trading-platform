import type { Position } from '@/api/types'
import { PositionCard } from '@/components/trading/PositionCard'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '../utils'

const closeTradeMock = vi.fn().mockResolvedValue(undefined)
const cancelPendingOrderMock = vi.fn().mockResolvedValue(undefined)
const approvePendingApprovalTradeMock = vi.fn().mockResolvedValue({
  status: 'ok',
  trade_id: 'trade-abc',
  limit_price: 21450,
})

vi.mock('@/api/client', async () => {
  const actual = await vi.importActual<typeof import('@/api/client')>('@/api/client')
  return {
    ...actual,
    api: {
      ...actual.api,
      closeTrade: (...args: unknown[]) => closeTradeMock(...args),
      cancelPendingOrder: (...args: unknown[]) => cancelPendingOrderMock(...args),
      approvePendingApprovalTrade: (...args: unknown[]) => approvePendingApprovalTradeMock(...args),
    },
  }
})

beforeEach(() => {
  closeTradeMock.mockClear()
  cancelPendingOrderMock.mockClear()
  approvePendingApprovalTradeMock.mockClear()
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
    manual: true,
    qualification_details: null,
    trade_alert: null,
    remaining_quantity: 2,
    initial_quantity: 2,
    status: 'open',
    ...overrides,
  }
}

describe('PositionCard — stop tightening label', () => {
  it('renders "Tighten on TP" when tightening_reason is tighten_on_tp', () => {
    render(
      <PositionCard
        position={makePosition({
          stop: {
            price: 5995,
            level: 'profile_default',
            tightening_reason: 'tighten_on_tp',
          },
        })}
      />,
    )
    expect(screen.getByText(/Tighten on TP/)).toBeInTheDocument()
    expect(screen.queryByText(/^TS$/)).not.toBeInTheDocument()
  })

  it('renders "Tighten on In-Profit" when tightening_reason is tighten_on_in_profit', () => {
    render(
      <PositionCard
        position={makePosition({
          stop: {
            price: 5998,
            level: 'profile_default',
            tightening_reason: 'tighten_on_in_profit',
          },
        })}
      />,
    )
    expect(screen.getByText(/Tighten on In-Profit/)).toBeInTheDocument()
    expect(screen.queryByText(/^TS$/)).not.toBeInTheDocument()
  })

  it('renders "Stale Trade Breakeven" when tightening_reason is stale_trade_be', () => {
    render(
      <PositionCard
        position={makePosition({
          stop: {
            price: 6000,
            level: 'profile_default',
            tightening_reason: 'stale_trade_be',
          },
        })}
      />,
    )
    expect(screen.getByText(/Stale Trade Breakeven/)).toBeInTheDocument()
  })

  it('renders "Custom (from IBKR)" when from_ibkr=true, even if tightening_reason is set', () => {
    render(
      <PositionCard
        position={makePosition({
          stop: {
            price: 5995,
            level: 'profile_default',
            from_ibkr: true,
            tightening_reason: 'tighten_on_tp',
          },
        })}
      />,
    )
    expect(screen.getByText(/Custom \(from IBKR\)/)).toBeInTheDocument()
    expect(screen.queryByText(/Tighten on TP/)).not.toBeInTheDocument()
  })

  it('falls back to level name when tightening_reason is null', () => {
    render(
      <PositionCard
        position={makePosition({
          stop: { price: 5995, level: 'd8ema', tightening_reason: null },
        })}
      />,
    )
    expect(screen.queryByText(/^TS$/)).not.toBeInTheDocument()
    expect(screen.queryByText(/Tighten on/)).not.toBeInTheDocument()
  })
})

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

  describe('approval-required (pending_approval)', () => {
    function makeApprovalRequired(overrides: Partial<Position> = {}): Position {
      return makePosition({
        status: 'pending_approval',
        limit_price: 21450,
        entry_price: 21450,
        ticker: 'MNQ',
        ...overrides,
      })
    }

    it('renders the PENDING (AR) badge instead of plain PENDING', () => {
      render(
        <PositionCard
          position={makeApprovalRequired()}
          isPending
          onEditPending={() => {}}
          onCancelPending={() => {}}
        />,
      )
      expect(screen.getByText(/PENDING \(AR\)/i)).toBeInTheDocument()
      // Plain "PENDING" should NOT appear on its own — the AR rendering replaces it.
      // (Use queryAllByText since "PENDING" appears inside "PENDING (AR)".)
      expect(screen.queryByText(/^PENDING$/)).not.toBeInTheDocument()
    })

    it('renders the Approve button when status=pending_approval', () => {
      render(
        <PositionCard
          position={makeApprovalRequired()}
          isPending
          onEditPending={() => {}}
          onCancelPending={() => {}}
        />,
      )
      expect(screen.getByRole('button', { name: /^approve$/i })).toBeInTheDocument()
    })

    it('regular pending (not AR) does NOT show the Approve button', () => {
      render(
        <PositionCard
          position={makePending()}
          isPending
          onEditPending={() => {}}
          onCancelPending={() => {}}
        />,
      )
      expect(screen.queryByRole('button', { name: /^approve$/i })).not.toBeInTheDocument()
    })

    it('clicking Approve opens confirmation dialog showing the limit price', async () => {
      render(
        <PositionCard
          position={makeApprovalRequired()}
          isPending
          onEditPending={() => {}}
          onCancelPending={() => {}}
        />,
      )

      screen.getByRole('button', { name: /^approve$/i }).click()
      expect(
        await screen.findByText(/Approve long MNQ Limit Order\?/i),
      ).toBeInTheDocument()
      // Confirmation dialog must surface the limit price the operator is about to submit.
      expect(screen.getByText(/\$21450/)).toBeInTheDocument()
    })

    it('confirming Approve calls api.approvePendingApprovalTrade + onCancelPending', async () => {
      // onCancelPending is reused as the refresh callback after a successful approval
      // (same parent-invalidation hook fires; see PositionCard.handleApprove).
      const onCancelPending = vi.fn()
      render(
        <PositionCard
          position={makeApprovalRequired()}
          isPending
          onEditPending={() => {}}
          onCancelPending={onCancelPending}
        />,
      )

      screen.getByRole('button', { name: /^approve$/i }).click()
      const confirmBtn = await screen.findByRole('button', { name: /approve & submit/i })
      confirmBtn.click()

      await waitFor(() => {
        expect(approvePendingApprovalTradeMock).toHaveBeenCalledWith('trade-abc')
      })
      await waitFor(() => {
        expect(onCancelPending).toHaveBeenCalled()
      })
    })

    it('"Keep Pending" dismisses the dialog without calling the API', async () => {
      render(
        <PositionCard
          position={makeApprovalRequired()}
          isPending
          onEditPending={() => {}}
          onCancelPending={() => {}}
        />,
      )

      screen.getByRole('button', { name: /^approve$/i }).click()
      const keepBtn = await screen.findByRole('button', { name: /keep pending/i })
      keepBtn.click()

      // API must not have been called.
      expect(approvePendingApprovalTradeMock).not.toHaveBeenCalled()
    })
  })

  it('does not render a per-row target Edit button for pending trades', () => {
    render(
      <PositionCard
        position={makePending({
          targets: [
            {
              points: 50,
              quantity: 1,
              price: 6050,
              level: { name: 'poc' },
              origin: 'auto',
              status: 'pending',
            },
          ],
        })}
        isPending
        onEditPending={() => {}}
        onCancelPending={() => {}}
      />,
    )
    // The planned TP shows read-only; editing a pending trade goes through the
    // trade-level Edit (ManualTradeDialog), not the inline target editor.
    expect(screen.queryByTitle('Edit targets')).not.toBeInTheDocument()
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
    // keryx_orders + ibkr_orders). Column names are now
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

describe('PositionCard — unified exits/targets section', () => {
  it('closed trade renders each fill with its broker price and a "filled" badge, and drops the separate Targets section', () => {
    const pos = makePosition({
      status: 'closed',
      closed_at: new Date().toISOString(),
      remaining_quantity: 0,
      exits: [
        {
          sequence: 1,
          quantity: 1,
          exit_price: 29170.75,
          exit_reason: 'tp:prior_rth_high',
          points: 44.5,
          pnl_dollars: 89,
          closed_at: new Date().toISOString(),
        },
        {
          sequence: 2,
          quantity: 1,
          exit_price: 29126.25,
          exit_reason: 'tp:on_high',
          points: 88.5,
          pnl_dollars: 177,
          closed_at: new Date().toISOString(),
        },
      ],
      // Stale JSONB status would say pending, but the backend resolves these to
      // filled from broker truth; the card must trust the resolved status.
      targets: [
        {
          points: 44.5,
          quantity: 1,
          price: 29170.75,
          level: { name: 'prior_rth_high' },
          origin: 'auto',
          status: 'filled',
        },
        {
          points: 88.5,
          quantity: 1,
          price: 29126.25,
          level: { name: 'on_high' },
          origin: 'auto',
          status: 'filled',
        },
      ],
    })
    render(<PositionCard position={pos} isClosed />)

    expect(screen.getByText('$29170.75')).toBeInTheDocument()
    expect(screen.getByText('$29126.25')).toBeInTheDocument()
    expect(screen.getAllByText('filled')).toHaveLength(2)
    // The duplicative lower "Targets:" block is gone.
    expect(screen.queryByText('Targets:')).not.toBeInTheDocument()
  })

  it('open trade shows a filled partial (badge) above a pending target with gray targeted points + inline Edit', () => {
    const pos = makePosition({
      status: 'open',
      remaining_quantity: 1,
      initial_quantity: 2,
      partial_exits: [
        {
          sequence: 1,
          quantity: 1,
          exit_price: 6050,
          exit_reason: 'tp:poc',
          points: 50,
          pnl_dollars: 250,
          closed_at: new Date().toISOString(),
        },
      ],
      targets: [
        {
          points: 50,
          quantity: 1,
          price: 6050,
          level: { name: 'poc' },
          origin: 'auto',
          status: 'filled',
        },
        {
          points: 80,
          quantity: 1,
          price: 6080,
          level: { name: 'vah' },
          origin: 'auto',
          status: 'pending',
        },
      ],
    })
    render(<PositionCard position={pos} onClose={() => {}} />)

    // Exactly one filled fill row (the consumed POC partial).
    expect(screen.getAllByText('filled')).toHaveLength(1)
    // The still-working VAH target shows its price + targeted points + an editor.
    expect(screen.getByText('$6080.00')).toBeInTheDocument()
    expect(screen.getByText(/\+80\.00 pts/)).toBeInTheDocument()
    expect(screen.getAllByTitle('Edit targets').length).toBeGreaterThanOrEqual(1)
  })

  it('hides the remainder target row', () => {
    const pos = makePosition({
      status: 'open',
      targets: [
        {
          points: 50,
          quantity: 1,
          price: 6050,
          level: { name: 'poc' },
          origin: 'auto',
          status: 'pending',
        },
        {
          points: 100,
          quantity: 1,
          price: 6100,
          level: { name: 'remainder' },
          origin: 'auto',
          status: 'pending',
        },
      ],
    })
    render(<PositionCard position={pos} onClose={() => {}} />)

    expect(screen.getByText('$6050.00')).toBeInTheDocument()
    expect(screen.queryByText('$6100.00')).not.toBeInTheDocument()
  })

  it('renders a compact "Stop:" line with price + edit button on open trades', () => {
    const pos = makePosition({ status: 'open', stop: { price: 5990, level: 'poc' } })
    render(<PositionCard position={pos} onClose={() => {}} />)

    expect(screen.getByText('Stop:')).toBeInTheDocument()
    expect(screen.getByText('$5990.00')).toBeInTheDocument()
    expect(screen.getByTitle('Set stop loss')).toBeInTheDocument()
  })
})
