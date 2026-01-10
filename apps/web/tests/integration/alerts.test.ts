/**
 * Integration tests for alerts API
 * Tests hit the real test backend at localhost:8100
 */
import { describe, it, expect, beforeAll } from 'vitest'
import { TEST_API_BASE, checkTestBackend } from '../utils'

describe('Alerts API', () => {
  beforeAll(async () => {
    const isAvailable = await checkTestBackend()
    if (!isAvailable) {
      throw new Error('Test backend not available. Start it with: docker-compose -f docker-compose.test.yml up -d')
    }
  })

  it('should return alerts with pagination', async () => {
    const response = await fetch(`${TEST_API_BASE}/alerts?limit=10&offset=0`)
    expect(response.ok).toBe(true)

    const data = await response.json()
    expect(data).toHaveProperty('items')
    expect(data).toHaveProperty('count')
    expect(data).toHaveProperty('limit')
    expect(data).toHaveProperty('offset')
    expect(Array.isArray(data.items)).toBe(true)
  })

  it('should filter alerts by type', async () => {
    const response = await fetch(`${TEST_API_BASE}/alerts?alert_type=trade&limit=10`)
    expect(response.ok).toBe(true)

    const data = await response.json()
    expect(data).toHaveProperty('items')
    // All returned items should be trade alerts (if any exist)
    for (const item of data.items) {
      expect(item.alert_type).toBe('trade')
    }
  })

  it('should return indicator versions', async () => {
    const response = await fetch(`${TEST_API_BASE}/alerts/indicator-versions`)
    expect(response.ok).toBe(true)

    const data = await response.json()
    expect(data).toHaveProperty('items')
    expect(data).toHaveProperty('count')
    expect(Array.isArray(data.items)).toBe(true)
  })

  it('should return skipped alerts', async () => {
    const response = await fetch(`${TEST_API_BASE}/alerts/skipped?limit=10`)
    expect(response.ok).toBe(true)

    const data = await response.json()
    expect(data).toHaveProperty('skipped_alerts')
    expect(data).toHaveProperty('count')
    expect(Array.isArray(data.skipped_alerts)).toBe(true)
  })
})
