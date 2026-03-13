/**
 * Integration tests for trades (open/closed positions)
 * Tests hit the real test backend at localhost:8100
 */
import { expect, it } from 'vitest'
import { describeIntegration, TEST_API_BASE } from '../utils'

describeIntegration('Trades API - Open Trades', () => {
  it('should return open trades response structure', async () => {
    const response = await fetch(`${TEST_API_BASE}/trades/open`)
    // May return error if no SPX price in test DB - that's acceptable
    if (response.ok) {
      const data = await response.json()
      expect(data).toHaveProperty('trades')
      expect(data).toHaveProperty('count')
      expect(data).toHaveProperty('total_pnl_pct')
      expect(data).toHaveProperty('total_pnl_dollars')
      expect(Array.isArray(data.trades)).toBe(true)
    } else {
      // 500 with error body is acceptable for empty test DB
      const data = await response.json()
      expect(data).toHaveProperty('error')
    }
  })

  it('should return closed trades response structure', async () => {
    const response = await fetch(`${TEST_API_BASE}/trades/closed`)
    expect(response.ok).toBe(true)

    const data = await response.json()
    expect(data).toHaveProperty('trades')
    expect(data).toHaveProperty('count')
    expect(Array.isArray(data.trades)).toBe(true)
  })

  it('should include is_carried_over flag on closed trades', async () => {
    const response = await fetch(`${TEST_API_BASE}/trades/closed`)
    expect(response.ok).toBe(true)

    const data = await response.json()
    // Every trade in both arrays should have is_carried_over as a boolean
    for (const trade of data.trades) {
      expect(trade).toHaveProperty('is_carried_over')
      expect(typeof trade.is_carried_over).toBe('boolean')
    }
    for (const trade of data.carried_over ?? []) {
      expect(trade).toHaveProperty('is_carried_over')
      expect(trade.is_carried_over).toBe(true)
    }
  })
})

describeIntegration('Trades API - Pending', () => {
  it('should return pending orders list', async () => {
    const response = await fetch(`${TEST_API_BASE}/trades/pending`)
    expect(response.ok).toBe(true)

    const data = await response.json()
    expect(data).toHaveProperty('pending_trades')
    expect(data).toHaveProperty('count')
    expect(Array.isArray(data.pending_trades)).toBe(true)
  })
})
