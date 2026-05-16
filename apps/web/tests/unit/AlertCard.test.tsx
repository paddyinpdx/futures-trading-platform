import { AlertCard } from '@/components/alerts/AlertCard'
import type { Alert } from '@/types/alert'
import { describe, expect, it } from 'vitest'
import { render, screen } from '../utils'

function makeAlert(overrides: Partial<Alert> = {}): Alert {
  return {
    id: 'alert-1',
    timestamp: new Date().toISOString(),
    ticker: 'MNQ',
    source: 'FVGREV',
    message: 'FVGREV|MNQ|bullish|21450',
    direction: 'long',
    price: 21450,
    alert_type: 'trade',
    qualification_details: { action: 'trade', tags: [] },
    ...overrides,
  }
}

describe('AlertCard — trade outcome badge', () => {
  it('renders "✓ Trade" badge when has_trade=true and pending_approval=false', () => {
    render(<AlertCard alert={makeAlert({ has_trade: true })} />)
    expect(screen.getByRole('button', { name: /^✓ Trade$/i })).toBeInTheDocument()
    // AR badge must NOT render when the trade is actually open/closed.
    expect(screen.queryByText(/Trade \(AR\)/)).not.toBeInTheDocument()
  })

  it('renders "⚠ Trade (AR)" badge when pending_approval=true', () => {
    render(<AlertCard alert={makeAlert({ pending_approval: true })} />)
    expect(screen.getByRole('button', { name: /⚠ Trade \(AR\)/i })).toBeInTheDocument()
    // Green ✓ Trade must NOT also render for the same alert.
    expect(screen.queryByText(/^✓ Trade$/)).not.toBeInTheDocument()
  })

  it('pending_approval takes precedence over has_trade when both flags are set', () => {
    // Defensive: if both flags ever coexist (an alert that already produced a
    // pending_approval trade is also has_trade=true in some downstream views),
    // AR badge wins so the operator sees the actionable state.
    render(
      <AlertCard alert={makeAlert({ has_trade: true, pending_approval: true })} />,
    )
    expect(screen.getByRole('button', { name: /⚠ Trade \(AR\)/i })).toBeInTheDocument()
    expect(screen.queryByText(/^✓ Trade$/)).not.toBeInTheDocument()
  })

  it('renders no trade badge when neither flag is set', () => {
    render(<AlertCard alert={makeAlert()} />)
    expect(screen.queryByText(/Trade \(AR\)/)).not.toBeInTheDocument()
    expect(screen.queryByText(/^✓ Trade$/)).not.toBeInTheDocument()
  })
})
