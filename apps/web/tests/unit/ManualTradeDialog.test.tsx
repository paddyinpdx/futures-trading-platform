import { ManualTradeDialog } from '@/components/trading/ManualTradeDialog'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { server } from '../mocks/server'
import { render, screen, waitFor } from '../utils'

// --- Mocks ------------------------------------------------------------------

const updatePendingOrderMock = vi.fn().mockResolvedValue(undefined)
const openManualTradeMock = vi.fn().mockResolvedValue({ id: 'new-trade' })
const getActiveProfileMock = vi.fn().mockResolvedValue({
  name: 'test',
  settings: { position: { quantity: 2, ticker: 'MES' } },
  is_active: true,
  is_system: false,
  description: null,
  created_at: new Date().toISOString(),
  updated_at: new Date().toISOString(),
})
// Default: plenty of headroom so the per-trade size (2) is the binding limit.
const getOrderCapacityMock = vi.fn().mockResolvedValue({
  in_rth: true,
  cap: 10,
  margin_window: 'RTH',
  open_contracts: 0,
  available: 10,
})

vi.mock('@/api/client', async () => {
  const actual = await vi.importActual<typeof import('@/api/client')>('@/api/client')
  return {
    ...actual,
    api: {
      ...actual.api,
      updatePendingOrder: (...args: unknown[]) => updatePendingOrderMock(...args),
      openManualTrade: (...args: unknown[]) => openManualTradeMock(...args),
      getActiveProfile: () => getActiveProfileMock(),
      getOrderCapacity: (...args: unknown[]) => getOrderCapacityMock(...args),
      // Defer to MSW for everything else by re-using the real impl
    },
  }
})

const fetchAllMock = vi.fn().mockResolvedValue(undefined)
vi.mock('@/stores/usePositionsStore', () => ({
  usePositionsStore: {
    getState: () => ({ fetchAll: fetchAllMock }),
  },
}))

vi.mock('@/stores/useSystemStore', () => ({
  useSystemStore: () => ({
    tickerPrices: { MES: { current: 6000 } },
    activeProfileTicker: 'MES',
  }),
}))

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}))

// PriceTargetEditor renders into a Dialog which fetches levels/zones; mock to
// avoid hitting a backend the unit test doesn't have.
beforeEach(() => {
  updatePendingOrderMock.mockClear()
  openManualTradeMock.mockClear()
  fetchAllMock.mockClear()
  getActiveProfileMock.mockClear()
  getOrderCapacityMock.mockClear()
  server.use(
    http.get('*/levels/current*', () => HttpResponse.json({ items: [], count: 0 })),
    http.get('*/zones/current*', () => HttpResponse.json({ items: [], count: 0 })),
    http.get(
      '*/trades/open*',
      () => HttpResponse.json({ trades: [], count: 0, total_pnl_pct: 0, total_pnl_dollars: 0 }),
    ),
  )
})

// --- Tests ------------------------------------------------------------------

describe('ManualTradeDialog — edit pending order', () => {
  const editingOrder = {
    id: 'pending-123',
    ticker: 'MES',
    direction: 'long' as const,
    limit_price: 6045,
    stop_price: 6035,
    quantity: 2,
    targets: [
      { points: 8, quantity: 2, level: 'tp1', price: 6053 },
    ],
  }

  it('title says "Edit Pending Order" when editingOrder is provided', async () => {
    render(
      <ManualTradeDialog open={true} onOpenChange={() => {}} editingOrder={editingOrder} />,
    )
    expect(await screen.findByText('Edit Pending Order')).toBeInTheDocument()
  })

  it('pre-populates limit price and quantity from editingOrder', async () => {
    render(
      <ManualTradeDialog open={true} onOpenChange={() => {}} editingOrder={editingOrder} />,
    )

    await screen.findByText('Edit Pending Order')

    const limitInput = screen.getByDisplayValue('6045')
    expect(limitInput).toBeInTheDocument()

    const qtyInput = screen.getByDisplayValue('2')
    expect(qtyInput).toBeInTheDocument()
  })

  it('renders pre-populated targets summary', async () => {
    render(
      <ManualTradeDialog open={true} onOpenChange={() => {}} editingOrder={editingOrder} />,
    )

    await screen.findByText('Edit Pending Order')
    // The summary line includes "2× $6053.00" + "(8.0 pts)"
    expect(screen.getByText(/2×/)).toBeInTheDocument()
    expect(screen.getByText('$6053.00')).toBeInTheDocument()
  })

  it('submit sends quantity + targets to updatePendingOrder', async () => {
    render(
      <ManualTradeDialog open={true} onOpenChange={() => {}} editingOrder={editingOrder} />,
    )

    await screen.findByText('Edit Pending Order')
    // Initial submit shows confirmation step
    screen.getByRole('button', { name: 'Confirm' }).click()
    await screen.findByText('Confirm Changes')
    screen.getByRole('button', { name: /confirm & submit/i }).click()

    await waitFor(() => {
      expect(updatePendingOrderMock).toHaveBeenCalledTimes(1)
    })

    expect(updatePendingOrderMock).toHaveBeenCalledWith(
      'pending-123',
      expect.objectContaining({
        direction: 'long',
        limit_price: 6045,
        quantity: 2,
        targets: [{ points: 8, quantity: 2, level: 'tp1' }],
      }),
    )
    // Refresh after edit
    expect(fetchAllMock).toHaveBeenCalled()
  })

  it('rejects submit when long stop is above entry price', async () => {
    const badOrder = { ...editingOrder, stop_price: 6100 }
    render(
      <ManualTradeDialog open={true} onOpenChange={() => {}} editingOrder={badOrder} />,
    )

    await screen.findByText('Edit Pending Order')
    screen.getByRole('button', { name: 'Confirm' }).click()
    await screen.findByText('Confirm Changes')
    screen.getByRole('button', { name: /confirm & submit/i }).click()

    // updatePendingOrder must not be called when stop is invalid
    await new Promise((r) => setTimeout(r, 50))
    expect(updatePendingOrderMock).not.toHaveBeenCalled()
  })
})

describe('ManualTradeDialog — new manual trade', () => {
  it('pre-fills quantity from active profile when opened (not editing)', async () => {
    render(<ManualTradeDialog open={true} onOpenChange={() => {}} />)

    // Title for new trade uses ticker
    await screen.findByText(/Open MES Position/)

    // Profile.position.quantity = 2; RTH, flat, no caps → defaults to 2.
    await waitFor(() => {
      expect(getActiveProfileMock).toHaveBeenCalled()
    })
    expect(screen.getByDisplayValue('2')).toBeInTheDocument()
  })

  it('clamps the default quantity to the server-reported available headroom', async () => {
    // Server says only 1 contract of headroom (e.g. overnight cap 1, or
    // cap minus open contracts) even though per-trade size is 2 — the
    // pre-filled qty must not exceed what would clear the margin gate
    // (2026-06-22 regression). The cap math lives server-side now.
    getOrderCapacityMock.mockResolvedValueOnce({
      in_rth: false,
      cap: 1,
      margin_window: 'overnight',
      open_contracts: 0,
      available: 1,
    })

    render(<ManualTradeDialog open={true} onOpenChange={() => {}} />)
    await screen.findByText(/Open MES Position/)
    await waitFor(() => expect(getOrderCapacityMock).toHaveBeenCalled())

    expect(screen.getByDisplayValue('1')).toBeInTheDocument()
  })

  it('floors the default quantity to 1 when no headroom remains', async () => {
    getOrderCapacityMock.mockResolvedValueOnce({
      in_rth: true,
      cap: 2,
      margin_window: 'RTH',
      open_contracts: 2,
      available: 0,
    })

    render(<ManualTradeDialog open={true} onOpenChange={() => {}} />)
    await screen.findByText(/Open MES Position/)
    await waitFor(() => expect(getOrderCapacityMock).toHaveBeenCalled())

    // available 0 → field still shows a submittable 1; the server gate rejects.
    expect(screen.getByDisplayValue('1')).toBeInTheDocument()
  })
})
