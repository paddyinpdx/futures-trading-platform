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
]

function installHandlers(levels = MOCK_LEVELS) {
  server.use(
    http.get('*/levels/current*', () => HttpResponse.json({ items: levels, count: levels.length })),
    http.get('*/zones/current*', () => HttpResponse.json({ items: [], count: 0 })),
    http.get(
      '*/trades/open*',
      () => HttpResponse.json({ trades: [], count: 0, total_pnl_pct: 0, total_pnl_dollars: 0 }),
    ),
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
  it('shows all levels within 75 pts regardless of direction (long)', async () => {
    installHandlers()
    renderEditor({ direction: 'long' })

    // 4 levels are within 75 pts: prior_rth_high (+40), D8EMA (+25),
    // prior_rth_low (-30), rvw_d (-10). D200EMA (-100) is outside range.
    await waitFor(() => {
      expect(screen.getByText('Prior RTH High')).toBeInTheDocument()
      expect(screen.getByText('D 8 EMA')).toBeInTheDocument()
      expect(screen.getByText('Prior RTH Low')).toBeInTheDocument()
      expect(screen.getByText('Daily VWAP')).toBeInTheDocument()
    })

    expect(screen.queryByText('D 200 EMA')).not.toBeInTheDocument()
  })

  it('shows all levels within 75 pts regardless of direction (short)', async () => {
    installHandlers()
    renderEditor({ direction: 'short' })

    // Same 4 levels visible — direction does NOT filter the list
    await waitFor(() => {
      expect(screen.getByText('Prior RTH High')).toBeInTheDocument()
      expect(screen.getByText('D 8 EMA')).toBeInTheDocument()
      expect(screen.getByText('Prior RTH Low')).toBeInTheDocument()
      expect(screen.getByText('Daily VWAP')).toBeInTheDocument()
    })

    expect(screen.queryByText('D 200 EMA')).not.toBeInTheDocument()
  })

  it('excludes levels beyond 75 pts from open price', async () => {
    installHandlers()
    renderEditor()

    // Wait for levels to load, then check the out-of-range level is absent
    await waitFor(() => {
      expect(screen.getByText('Prior RTH High')).toBeInTheDocument()
    })

    expect(screen.queryByText('D 200 EMA')).not.toBeInTheDocument()
    // Header should say 4 levels, not 5
    expect(screen.getByText('Levels (4)')).toBeInTheDocument()
  })
})

describe('PriceTargetEditor price validation', () => {
  it('blocks selecting a level below price for long target', async () => {
    installHandlers()

    const alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => {})

    renderEditor({ direction: 'long', currentPrice: OPEN_PRICE })

    // Wait for levels to load
    await waitFor(() => {
      expect(screen.getByText('Prior RTH Low')).toBeInTheDocument()
    })

    // Click a level below current price — should trigger validation alert
    const levelButton = screen.getByText('Prior RTH Low').closest('button')!
    levelButton.click()

    expect(alertSpy).toHaveBeenCalledWith(
      expect.stringContaining('Target must be above current price'),
    )

    alertSpy.mockRestore()
  })

  it('blocks selecting a level above price for short target', async () => {
    installHandlers()

    const alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => {})

    renderEditor({ direction: 'short', currentPrice: OPEN_PRICE })

    // Wait for levels to load
    await waitFor(() => {
      expect(screen.getByText('Prior RTH High')).toBeInTheDocument()
    })

    // Click a level above current price — should trigger validation alert
    const levelButton = screen.getByText('Prior RTH High').closest('button')!
    levelButton.click()

    expect(alertSpy).toHaveBeenCalledWith(
      expect.stringContaining('Target must be below current price'),
    )

    alertSpy.mockRestore()
  })
})
