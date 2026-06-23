import { PriceTargetEditor } from '@/components/trading/PriceTargetEditor'
import { http, HttpResponse } from 'msw'
import { describe, expect, it } from 'vitest'
import { server } from '../mocks/server'
import { render, screen, waitFor } from '../utils'

// --- MSW Handlers -----------------------------------------------------------

/** Levels around reference price of 6000 */
const MOCK_LEVELS = [
  {
    name: 'prior_rth_high',
    display_name: 'Prior RTH High',
    price: 6040,
    source: 'KDL',
    timestamp: new Date().toISOString(),
  },
  {
    name: 'D8EMA',
    display_name: 'D 8 EMA',
    price: 6025,
    source: 'MA',
    timestamp: new Date().toISOString(),
  },
  {
    name: 'prior_rth_low',
    display_name: 'Prior RTH Low',
    price: 5970,
    source: 'KDL',
    timestamp: new Date().toISOString(),
  },
  {
    name: 'rvw_d',
    display_name: 'Daily VWAP',
    price: 5990,
    source: 'RVW',
    timestamp: new Date().toISOString(),
  },
  {
    name: 'D200EMA',
    display_name: 'D 200 EMA',
    price: 5900,
    source: 'MA',
    timestamp: new Date().toISOString(),
  },
  {
    name: 'D50EMA',
    display_name: 'D 50 EMA',
    price: 5850,
    source: 'MA',
    timestamp: new Date().toISOString(),
  },
  {
    name: 'weekly_high',
    display_name: 'Weekly High',
    price: 6150,
    source: 'KDL',
    timestamp: new Date().toISOString(),
  },
]

function installHandlers(levels = MOCK_LEVELS) {
  server.use(
    http.get('*/levels/current*', () => HttpResponse.json({ items: levels, count: levels.length })),
    http.get('*/zones/current*', () => HttpResponse.json({ items: [], count: 0 })),
    http.get(
      '*/trades/open*',
      () => HttpResponse.json({ trades: [], count: 0, total_pnl_pct: 0, total_pnl_dollars: 0 }),
    ),
    http.get('*/trading-profiles/active', () =>
      HttpResponse.json({
        name: 'test',
        settings: {
          management: {
            exit_settings: {
              take_profit: {
                fixed_twotp: { enabled: true, tp1_pts: 100, tp1_qty: 1, tp2_pts: 100, tp2_qty: 1 },
              },
            },
          },
        },
        is_active: true,
        is_system: false,
        description: null,
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
      })),
  )
}

// --- Helpers ----------------------------------------------------------------

const OPEN_PRICE = 6000

function renderEditor(overrides: Partial<Parameters<typeof PriceTargetEditor>[0]> = {}) {
  const defaults = {
    isOpen: true,
    onClose: () => {},
    tradeId: 'test-trade-id',
    ticker: 'MES',
    currentPrice: OPEN_PRICE,
    direction: 'long' as const,
    onUpdate: () => {},
  }
  return render(<PriceTargetEditor {...defaults} {...overrides} />)
}

// --- Tests ------------------------------------------------------------------

describe('PriceTargetEditor price validation', () => {
  it('validates custom price entry for long stop', async () => {
    installHandlers()

    const alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => {})

    // Use stop mode — custom stop is now a card-style button
    renderEditor({ direction: 'long', initialMode: 'stop', currentPrice: OPEN_PRICE })

    await waitFor(() => {
      expect(screen.getByText('Custom Price')).toBeInTheDocument()
    })

    // Enter a custom price above current — should trigger validation for long stop
    const input = screen.getByRole('spinbutton')

    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, '6050')
    input.dispatchEvent(new Event('change', { bubbles: true }))
    input.dispatchEvent(new Event('input', { bubbles: true }))

    // Click the Custom Price card button to attempt selection
    const customCard = screen.getByText('Custom Price').closest('button')!
    customCard.click()

    expect(alertSpy).toHaveBeenCalledWith(
      expect.stringContaining('Stop must be below current price'),
    )

    alertSpy.mockRestore()
  })

  it('validates custom price entry for short stop (must be above current)', async () => {
    installHandlers()
    const alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => {})

    renderEditor({ direction: 'short', initialMode: 'stop', currentPrice: OPEN_PRICE })

    await waitFor(() => {
      expect(screen.getByText('Custom Price')).toBeInTheDocument()
    })

    const input = screen.getByRole('spinbutton')
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, '5950')
    input.dispatchEvent(new Event('change', { bubbles: true }))
    input.dispatchEvent(new Event('input', { bubbles: true }))

    const customCard = screen.getByText('Custom Price').closest('button')!
    customCard.click()

    expect(alertSpy).toHaveBeenCalledWith(
      expect.stringContaining('Stop must be above current price'),
    )

    alertSpy.mockRestore()
  })
})

describe('PriceTargetEditor onSelect callback', () => {
  it('Set Target button is disabled when nothing selected and no remainder', async () => {
    installHandlers()
    server.use(
      http.get('*/trading-profiles/active', () =>
        HttpResponse.json({
          name: 'test',
          settings: {
            management: {
              exit_settings: {
                take_profit: {
                  fixed_twotp: {
                    enabled: true,
                    tp1_pts: 100,
                    tp1_qty: 1,
                    tp2_pts: 100,
                    tp2_qty: 1,
                  },
                },
              },
            },
          },
          is_active: true,
          is_system: false,
          description: null,
          created_at: new Date().toISOString(),
          updated_at: new Date().toISOString(),
        })),
    )

    renderEditor({ direction: 'long', initialMode: 'target' })

    await waitFor(() => {
      expect(screen.getByRole('button', { name: /set target/i })).toBeInTheDocument()
    })

    const setTargetBtn = screen.getByRole('button', { name: /set target/i })
    expect(setTargetBtn).toBeDisabled()
  })
})

describe('PriceTargetEditor reprice (open trade)', () => {
  it('locks quantity and preserves the other slot when repricing TP2', async () => {
    // The bug on trade d6c0cad1: repricing one TP reverted the other. In reprice
    // mode the slot quantity is fixed by the bracket (no qty UI) and the other
    // slots are carried through, so setting TP2 can't drop TP1.
    installHandlers()
    let captured: { targets: Array<{ points: number; quantity: number; level: string }> } | null =
      null
    server.use(
      http.patch('*/trades/*/price-profit-target', async ({ request }) => {
        captured = (await request.json()) as typeof captured
        return HttpResponse.json({ status: 'ok', trade_id: 'test-trade-id' })
      }),
    )

    renderEditor({
      direction: 'short',
      initialMode: 'target',
      currentPrice: 6000,
      entryPrice: 6100,
      remainingQuantity: 2,
      repriceSlotIndex: 1,
      initialTargets: [
        { points: 130, quantity: 1, level: 'prior_rth_low', price: 5970 },
        { points: 1500, quantity: 1, level: 'placeholder', price: 4600 },
      ],
    })

    await waitFor(() => {
      expect(screen.getByText(/Edit TP 2 Price/i)).toBeInTheDocument()
    })

    // Quantity configuration must NOT be offered — qty is fixed by the bracket.
    expect(screen.queryByText('Take Profit Configuration')).not.toBeInTheDocument()

    const input = screen.getByRole('spinbutton')
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, '5950')
    input.dispatchEvent(new Event('change', { bubbles: true }))
    input.dispatchEvent(new Event('input', { bubbles: true }))

    await waitFor(() => {
      const setBtn = screen.getByRole('button', { name: /set tp price/i })
      expect(setBtn).not.toBeDisabled()
    })
    screen.getByRole('button', { name: /set tp price/i }).click()

    await waitFor(() => {
      expect(captured).not.toBeNull()
    })
    const targets = captured!.targets
    expect(targets).toHaveLength(2)
    expect(targets.every(t => t.quantity === 1)).toBe(true)
    // TP1 carried through untouched
    expect(targets.some(t => t.level === 'prior_rth_low')).toBe(true)
    // TP2 is now a real target at the entered price (short: 6100 − 5950 = 150 pts)
    const tp2 = targets.find(t => t.level === 'custom')
    expect(tp2).toBeDefined()
    expect(tp2!.points).toBeCloseTo(150)
  })
})
