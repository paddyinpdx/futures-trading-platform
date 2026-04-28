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
                key_level: { enabled: true, max_targets: 2, distribution: [30, 70] },
                remainder: { enabled: true, points: 40 },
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

describe('PriceTargetEditor level filtering', () => {
  it('target mode shows only profit-side levels for long', async () => {
    installHandlers()
    renderEditor({ direction: 'long', initialMode: 'target' })

    // Long target: only levels above price (Prior RTH High +40, D 8 EMA +25)
    await waitFor(() => {
      expect(screen.getByText('Prior RTH High')).toBeInTheDocument()
      expect(screen.getByText('D 8 EMA')).toBeInTheDocument()
    })

    // Levels below price should be filtered out
    expect(screen.queryByText('Prior RTH Low')).not.toBeInTheDocument()
    expect(screen.queryByText('Daily VWAP')).not.toBeInTheDocument()
    expect(screen.queryByText('D 200 EMA')).not.toBeInTheDocument()
    expect(screen.getByText('Levels (2)')).toBeInTheDocument()
  })

  it('target mode shows only profit-side levels for short', async () => {
    installHandlers()
    renderEditor({ direction: 'short', initialMode: 'target' })

    // Short target: only levels below price (Prior RTH Low -30, Daily VWAP -10)
    await waitFor(() => {
      expect(screen.getByText('Prior RTH Low')).toBeInTheDocument()
      expect(screen.getByText('Daily VWAP')).toBeInTheDocument()
    })

    // Levels above price should be filtered out
    expect(screen.queryByText('Prior RTH High')).not.toBeInTheDocument()
    expect(screen.queryByText('D 8 EMA')).not.toBeInTheDocument()
    // D 200 EMA is 100 pts below — within 2% window (120 pts)
    expect(screen.getByText('D 200 EMA')).toBeInTheDocument()
    // D 50 EMA is 150 pts below — outside 2% window
    expect(screen.queryByText('D 50 EMA')).not.toBeInTheDocument()
    expect(screen.getByText('Levels (3)')).toBeInTheDocument()
  })

  it('stop mode shows only stop-side levels for long', async () => {
    installHandlers()
    renderEditor({ direction: 'long', initialMode: 'stop' })

    // Long stop: only levels below price (Prior RTH Low -30, Daily VWAP -10, D 200 EMA -100)
    await waitFor(() => {
      expect(screen.getByText('Prior RTH Low')).toBeInTheDocument()
      expect(screen.getByText('Daily VWAP')).toBeInTheDocument()
    })

    expect(screen.queryByText('Prior RTH High')).not.toBeInTheDocument()
    expect(screen.queryByText('D 8 EMA')).not.toBeInTheDocument()
    // D 200 EMA is 100 pts below — within 2% window
    expect(screen.getByText('D 200 EMA')).toBeInTheDocument()
    // D 50 EMA is 150 pts below — outside 2% window
    expect(screen.queryByText('D 50 EMA')).not.toBeInTheDocument()
  })

  it('stop mode shows only stop-side levels for short', async () => {
    installHandlers()
    renderEditor({ direction: 'short', initialMode: 'stop' })

    // Short stop: only levels above price (Prior RTH High +40, D 8 EMA +25)
    await waitFor(() => {
      expect(screen.getByText('Prior RTH High')).toBeInTheDocument()
      expect(screen.getByText('D 8 EMA')).toBeInTheDocument()
    })

    expect(screen.queryByText('Prior RTH Low')).not.toBeInTheDocument()
    expect(screen.queryByText('Daily VWAP')).not.toBeInTheDocument()
    expect(screen.queryByText('D 200 EMA')).not.toBeInTheDocument()
  })

  it('excludes levels beyond 2% window from open price', async () => {
    installHandlers()
    renderEditor({ direction: 'long', initialMode: 'target' })

    await waitFor(() => {
      expect(screen.getByText('Prior RTH High')).toBeInTheDocument()
    })

    // Weekly High is 150 pts above — excluded by 2% window (120 pts at $6000)
    expect(screen.queryByText('Weekly High')).not.toBeInTheDocument()
  })
})

describe('PriceTargetEditor price validation', () => {
  it('validates custom price entry for long stop', async () => {
    installHandlers()

    const alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => {})

    // Use stop mode — custom stop is now a card-style button
    renderEditor({ direction: 'long', initialMode: 'stop', currentPrice: OPEN_PRICE })

    await waitFor(() => {
      expect(screen.getByText('Prior RTH Low')).toBeInTheDocument()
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
      expect(screen.getByText('Prior RTH High')).toBeInTheDocument()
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
  it('emits {stopPrice, stopLevel, stopDisplayName} when stop level chosen', async () => {
    installHandlers()
    const onSelect = vi.fn()
    const onClose = vi.fn()

    renderEditor({
      direction: 'long',
      initialMode: 'stop',
      currentPrice: OPEN_PRICE,
      onSelect,
      onClose,
    })

    await waitFor(() => {
      expect(screen.getByText('Prior RTH Low')).toBeInTheDocument()
    })

    // Click the Prior RTH Low card to select the stop
    screen.getByText('Prior RTH Low').closest('button')!.click()

    // Then click Set Stop
    await waitFor(() => {
      const setBtn = screen.getByRole('button', { name: /set stop/i })
      expect(setBtn).not.toBeDisabled()
    })
    screen.getByRole('button', { name: /set stop/i }).click()

    await waitFor(() => {
      expect(onSelect).toHaveBeenCalledTimes(1)
    })
    expect(onSelect).toHaveBeenCalledWith({
      stopPrice: 5970,
      stopLevel: 'prior_rth_low',
      stopDisplayName: 'Prior RTH Low',
    })
    expect(onClose).toHaveBeenCalled()
  })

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
                  key_level: { enabled: true, max_targets: 2, distribution: [50, 50] },
                  remainder: { enabled: false, points: 40 },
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
      expect(screen.getByText('Prior RTH High')).toBeInTheDocument()
    })

    const setTargetBtn = screen.getByRole('button', { name: /set target/i })
    expect(setTargetBtn).toBeDisabled()
  })
})
