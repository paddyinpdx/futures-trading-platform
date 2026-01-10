/**
 * Integration tests for backtest API
 * Tests hit the real test backend at localhost:8100
 */
import { describe, it, expect, beforeAll } from 'vitest'
import { TEST_API_BASE, checkTestBackend } from '../utils'

describe('Backtest API', () => {
  beforeAll(async () => {
    const isAvailable = await checkTestBackend()
    if (!isAvailable) {
      throw new Error('Test backend not available. Start it with: docker-compose -f docker-compose.test.yml up -d')
    }
  })

  it('should return available dates', async () => {
    const response = await fetch(`${TEST_API_BASE}/backtest/available-dates?days=30`)
    expect(response.ok).toBe(true)

    const data = await response.json()
    // API returns available_dates, not dates
    expect(data).toHaveProperty('available_dates')
    expect(Array.isArray(data.available_dates)).toBe(true)
  })

  it('should return available dates with correct structure', async () => {
    const response = await fetch(`${TEST_API_BASE}/backtest/available-dates?days=30`)
    const data = await response.json()

    // Check structure if any dates exist
    if (data.available_dates && data.available_dates.length > 0) {
      const dateInfo = data.available_dates[0]
      expect(dateInfo).toHaveProperty('date')
      expect(dateInfo).toHaveProperty('trade_alert_count')
      expect(dateInfo).toHaveProperty('price_count')
    }
  })

  it('should return backtest runs list', async () => {
    const response = await fetch(`${TEST_API_BASE}/backtest/runs?limit=10`)
    expect(response.ok).toBe(true)

    const data = await response.json()
    expect(data).toHaveProperty('runs')
    expect(data).toHaveProperty('total')
    expect(Array.isArray(data.runs)).toBe(true)
  })

  it('should reject invalid date format in backtest', async () => {
    const response = await fetch(`${TEST_API_BASE}/backtest`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        date: 'invalid-date',
      }),
    })
    expect(response.ok).toBe(false)
    expect(response.status).toBe(422) // Validation error
  })
})

describe('Reports API', () => {
  beforeAll(async () => {
    const isAvailable = await checkTestBackend()
    if (!isAvailable) {
      throw new Error('Test backend not available')
    }
  })

  it('should return reports list', async () => {
    const response = await fetch(`${TEST_API_BASE}/reports?limit=10`)
    expect(response.ok).toBe(true)

    const data = await response.json()
    expect(data).toHaveProperty('items')
    expect(data).toHaveProperty('count')
    expect(Array.isArray(data.items)).toBe(true)
  })

  it('should return daily report structure', async () => {
    const response = await fetch(`${TEST_API_BASE}/reports/daily`)
    // May return 404 if no data for today, which is fine
    expect([200, 404]).toContain(response.status)

    if (response.ok) {
      const data = await response.json()
      expect(data).toHaveProperty('date')
      // Report structure may vary - just check it has a date
    }
  })
})
