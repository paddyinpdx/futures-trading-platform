/**
 * Integration tests for positions and trades
 * Tests hit the real test backend at localhost:8100
 */
import { describe, it, expect, beforeAll } from 'vitest'
import { TEST_API_BASE, checkTestBackend } from '../utils'

describe('Positions API', () => {
  beforeAll(async () => {
    const isAvailable = await checkTestBackend()
    if (!isAvailable) {
      throw new Error('Test backend not available. Start it with: docker-compose -f docker-compose.test.yml up -d')
    }
  })

  it('should return open positions response structure', async () => {
    const response = await fetch(`${TEST_API_BASE}/positions/open`)
    // May return error if no SPX price in test DB - that's acceptable
    if (response.ok) {
      const data = await response.json()
      expect(data).toHaveProperty('positions')
      expect(data).toHaveProperty('current_price')
      expect(data).toHaveProperty('open_positions')
      expect(Array.isArray(data.positions)).toBe(true)
    } else {
      // 500 with error body is acceptable for empty test DB
      const data = await response.json()
      expect(data).toHaveProperty('error')
    }
  })

  it('should return closed positions response structure', async () => {
    const response = await fetch(`${TEST_API_BASE}/positions/closed`)
    expect(response.ok).toBe(true)

    const data = await response.json()
    expect(data).toHaveProperty('positions')
    expect(data).toHaveProperty('count')
    expect(Array.isArray(data.positions)).toBe(true)
  })

  it('should return positions summary', async () => {
    const response = await fetch(`${TEST_API_BASE}/positions/summary`)
    // May return error if no SPX price in test DB
    if (response.ok) {
      const data = await response.json()
      expect(data).toHaveProperty('open_count')
      expect(data).toHaveProperty('closed_count')
      expect(data).toHaveProperty('total_pnl_dollars')
      expect(typeof data.open_count).toBe('number')
    } else {
      const data = await response.json()
      expect(data).toHaveProperty('error')
    }
  })
})

describe('Trades API', () => {
  beforeAll(async () => {
    const isAvailable = await checkTestBackend()
    if (!isAvailable) {
      throw new Error('Test backend not available')
    }
  })

  it('should return open trades list', async () => {
    const response = await fetch(`${TEST_API_BASE}/trades`)
    expect(response.ok).toBe(true)

    const data = await response.json()
    expect(data).toHaveProperty('open_trades')
    expect(data).toHaveProperty('count')
    expect(Array.isArray(data.open_trades)).toBe(true)
  })

  it('should return pending orders list', async () => {
    const response = await fetch(`${TEST_API_BASE}/trades/pending`)
    expect(response.ok).toBe(true)

    const data = await response.json()
    expect(data).toHaveProperty('pending_trades')
    expect(data).toHaveProperty('count')
    expect(Array.isArray(data.pending_trades)).toBe(true)
  })
})
